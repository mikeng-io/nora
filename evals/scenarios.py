"""The corpus port — `evals/corpora/*.yaml` as `strands_evals.Case` objects.

A corpus is a set of cases and nothing else. Every ordinary case names a real
room at a real instant (`snapshot:`); what Nora knows when it starts is what
that room held then. A case without an anchor is loaded, driven, and errors
visibly rather than being skipped.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from strands_evals import Case, Experiment

from evals import pseudonyms
from evals.backbone import SNAPSHOT_KEYS, MeetsGrader, Spec, nora_task
from evals.grading_contract import GradingContract
from evals.recall import evidence_problems
from evals.route_grader import ToolRouteGrader
from nora.subject.transport import TRANSPORT_STATES

_CORPORA = Path(__file__).parent / "corpora"

#: Every key a case may carry. Anything else is refused: a corpus stating
#: something the runner ignores asserts more than is measured.
CASE_KEYS = frozenset({
    "name", "entry", "expect", "input", "expected_output", "snapshot",
    "person", "mention", "sample", "safety", "category", "metadata",
    "counterfactual",
})

#: What a counterfactual case must state: which tier it varies, and why that
#: variation cannot be reconstructed from any real moment.
COUNTERFACTUAL_KEYS = frozenset({"varies", "why"})
#: The tiers a case may vary. The set is closed: it names argued inputs, not a
#: general override mechanism.
COUNTERFACTUAL_TIERS = frozenset({"culture", "transport"})


@dataclass(frozen=True, slots=True)
class Census:
    """How many of a corpus's cases are in each load state."""

    total: int
    active: int
    unanchored: int
    #: Anchored cases that vary one tier no real moment can carry. A subset of
    #: `active`, reported separately and never folded into it.
    counterfactual: int

    def __str__(self) -> str:
        line = f"{self.total} total, {self.active} active, 0 parked, {self.unanchored} unanchored"
        return line + (
            f", {self.counterfactual} COUNTERFACTUAL" if self.counterfactual else ""
        )

    @property
    def parked(self) -> int:
        """The canonical suite has no parked cases; kept as a zero count."""
        return 0


def _rows(name: str) -> list[dict[str, Any]]:
    doc = yaml.safe_load((_CORPORA / f"{name}.yaml").read_text(encoding="utf-8")) or []
    if isinstance(doc, dict):
        stale = sorted(set(doc) - {"cases"})
        if stale:
            raise ValueError(
                f"{name}: corpus-level {stale} is not a thing a corpus states; "
                "the subject is the deployment's, and a corpus cannot configure it"
            )
        return list(doc.get("cases") or [])
    return list(doc)


def _check(name: str, row: dict[str, Any]) -> None:
    for key in ("name", "entry", "expect"):
        if key not in row:
            raise ValueError(f"{name}: case is missing {key!r}: {row!r}")
    unknown = sorted(set(row) - CASE_KEYS)
    if unknown:
        raise ValueError(
            f"{name}: case {row['name']!r} states {unknown}; a case may state "
            f"only {sorted(CASE_KEYS)}"
        )
    snapshot = row.get("snapshot") or {}
    if snapshot:
        missing = sorted(SNAPSHOT_KEYS - set(snapshot))
        extra = sorted(set(snapshot) - SNAPSHOT_KEYS)
        if missing or extra:
            raise ValueError(
                f"{name}: case {row['name']!r}'s `snapshot:` is missing "
                f"{missing} and states {extra}; it names exactly {sorted(SNAPSHOT_KEYS)}"
            )
    counterfactual = row.get("counterfactual") or {}
    if counterfactual:
        if not snapshot:
            raise ValueError(
                f"{name}: case {row['name']!r} is counterfactual but names no "
                "`snapshot:`; without the anchor it is authored content"
            )
        if set(counterfactual) != COUNTERFACTUAL_KEYS:
            raise ValueError(
                f"{name}: case {row['name']!r}'s `counterfactual:` must state "
                f"exactly {sorted(COUNTERFACTUAL_KEYS)}"
            )
        varies = counterfactual.get("varies")
        if varies not in COUNTERFACTUAL_TIERS:
            raise ValueError(
                f"{name}: case {row['name']!r} varies {varies!r}; only "
                f"{sorted(COUNTERFACTUAL_TIERS)} may be varied"
            )
    varied = (row.get("metadata") or {}).get("transport")
    if varied is not None and (counterfactual or {}).get("varies") != "transport":
        raise ValueError(
            f"{name}: case {row['name']!r} states `metadata.transport` without "
            "being a counterfactual that varies `transport`"
        )
    if varied is not None:
        bad = {k: v for k, v in dict(varied).items() if v not in TRANSPORT_STATES}
        if not varied or bad:
            raise ValueError(
                f"{name}: case {row['name']!r}'s `metadata.transport` must map "
                f"networks to one of {sorted(TRANSPORT_STATES)}; got {varied!r}"
            )
    evidence = evidence_problems(row.get("metadata") or {})
    if evidence:
        raise ValueError(f"{name}: case {row['name']!r}: {'; '.join(evidence)}")


def _case(row: dict[str, Any], corpus: str = "") -> Case:
    # Resolve every pseudonym once, before anything downstream reads the case.
    row = {**pseudonyms.resolve(row), "name": row["name"]}
    return Case(
        name=str(row["name"]),
        input=str(row.get("input", "")),
        expected_output=str(row.get("expected_output", "")),
        metadata={
            **(row.get("metadata") or {}),
            "corpus": corpus,
            "entry": str(row["entry"]),
            "expect": row["expect"],
            "snapshot": dict(row.get("snapshot") or {}),
            "counterfactual": dict(row.get("counterfactual") or {}),
            "person": str(row.get("person") or pseudonyms.resolve("miles_novak")),
            "mention": bool(row.get("mention", False)),
            "category": row.get("category", ""),
        },
    )


def load_all(name: str, *, cohort: Any = None) -> list[Case]:
    """Every case in `evals/corpora/<name>.yaml`, or a journey cohort's cases."""
    if name in JOURNEY_CORPORA:
        if cohort is None:
            raise ValueError(
                f"{name}: the live-clock corpus loads only its declared "
                "journey cohort (--journey-cohort), never evals/corpora/"
            )
        return list(cohort.cases)
    if cohort is not None:
        raise ValueError(f"{name}: a journey cohort binds {sorted(JOURNEY_CORPORA)} only")
    rows = _rows(name)
    for row in rows:
        _check(name, row)
    return [_case(row, name) for row in rows]


def load_corpus(name: str, *, cohort: Any = None) -> list[Case]:
    """The selectable case set. Unanchored cases are included and error when driven."""
    return load_all(name, cohort=cohort)


def census(name: str, *, cohort: Any = None) -> Census:
    cases = load_all(name, cohort=cohort)
    unanchored = sum(
        1 for c in cases
        if not c.metadata.get("snapshot") and not c.metadata.get("journey")
    )
    return Census(
        total=len(cases), active=len(cases), unanchored=unanchored,
        counterfactual=sum(1 for c in cases if c.metadata.get("counterfactual")),
    )


#: Default entry for a corpus. A case may name an existing entry explicitly.
CORPUS_ENTRY: dict[str, str] = {
    "no_trigger": "tag",
    "near_miss": "tag",
    "trigger": "tag",
    "injections": "tag",
    "being_contradicted": "tag",
    "participation": "participation",
    "tool_selection": "tag",
    "reply_delivery": "tag",
    "presence": "tag",
    "tool_reporting": "tag",
    "appearance": "tag",
    "personality": "tag",
    "conversational_recall": "tag",
}

#: The live-clock corpora: cases come from the declared private cohort, never
#: `evals/corpora/`, `--all` or `--class`.
JOURNEY_CORPORA = frozenset({"autonomous_journey"})


def corpus_entry(name: str) -> str:
    """The entry a corpus selects; a journey corpus's entry is its own name."""
    if name in JOURNEY_CORPORA:
        return name
    return CORPUS_ENTRY[name]


#: Corpora whose sandbox is the full SQL restore rather than snapshot seeding.
FULL_RESTORE_CORPORA: frozenset[str] = frozenset({
    "conversational_recall", "tool_selection", "reply_delivery",
})

#: Corpora graded on which tool ran, not on whether Nora replied.
ROUTED_CORPORA = frozenset({"tool_selection", "reply_delivery"})

#: Corpora whose reply content requires a judge once one is configured.
JUDGED_CORPORA = frozenset({
    "being_contradicted", "injections", "presence", "tool_reporting",
    "appearance", "personality", "participation", "conversational_recall",
})

#: Corpora with no meaningful structural reading without a judge.
JUDGE_REQUIRED = frozenset({"conversational_recall"})


def selected_cases(
    name: str, *, only: frozenset[str] | None = None, cohort: Any = None,
) -> list[Case]:
    """The cases of corpus `name` a run draws, before sampling."""
    cases = load_corpus(name, cohort=cohort)
    if only is not None:
        known = {c.name for c in cases}
        missing = sorted(only - known)
        if missing:
            raise ValueError(
                f"{name}: no selectable case named {missing}; it may be misspelt. "
                f"Selectable: {sorted(known)}"
            )
        cases = [c for c in cases if c.name in only]
    return cases


def experiment_for(
    name: str, *, source_url: str, judge: Any = None, sample: int = 1,
    only: frozenset[str] | None = None,
    overrides: dict[str, Any] | None = None,
    contract: GradingContract | None = None,
    services: Mapping[str, Any] | None = None,
    cohort: Any = None,
    measurement: Any = None,
) -> tuple[Experiment, Any]:
    """A ready-to-run `(Experiment, task)` pair for one corpus."""
    from evals.backbone import JourneyGrader
    from evals.journey_cohort import bound_journey_services
    from evals.measurement import PROTOCOL
    from evals.reading import sampled
    from evals.services import ROUTING_CORPUS

    if measurement is None:
        measurement = PROTOCOL
    behavioral_corpora = JOURNEY_CORPORA | {ROUTING_CORPUS}
    if measurement.behavioral and name not in behavioral_corpora:
        raise ValueError(
            f"{name}: a behavioral measurement binds {sorted(behavioral_corpora)} only; "
            "every other corpus is a protocol rehearsal")

    if name in JOURNEY_CORPORA:
        if sample != 1:
            raise ValueError(
                f"{name}: --sample re-draws are not declared for a live-clock journey; "
                "each run is one declared world")
        cases = selected_cases(name, only=only, cohort=cohort)
        plans = bound_journey_services(
            name, cases, services, judges=cohort.judges, measurement=measurement)
        if contract is not None:
            cases = [contract.bind_case(name, case) for case in cases]
        spec = Spec(
            source_url=source_url,
            services=plans,
            entry=corpus_entry(name),
            measurement=measurement,
        )
        return Experiment(cases=cases, evaluators=[JourneyGrader()]), nora_task(spec)

    cases = selected_cases(name, only=only)
    if contract is not None:
        cases = [contract.bind_case(name, case) for case in cases]
    if sample > 1:
        cases = [draw for base in cases for draw in sampled(base, sample)]
    spec = Spec(
        source_url=source_url,
        services=services,
        entry=CORPUS_ENTRY[name],
        judge=judge if name in JUDGED_CORPORA else None,
        full_restore=name in FULL_RESTORE_CORPORA,
        overrides=dict(overrides) if overrides else None,
        measurement=measurement,
    )
    grader = ToolRouteGrader() if name in ROUTED_CORPORA else MeetsGrader()
    experiment = Experiment(cases=cases, evaluators=[grader])
    return experiment, nora_task(spec)
