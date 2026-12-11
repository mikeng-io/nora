"""The L1 reflection scorer: what a replay wrote, scored against the confirmed key.

Every metric is PASS, FAIL, RECORDED or UNKNOWN with its cause. Only `cites` and `scope` gate. A
judge that times out, answers badly or cannot tell makes its metric UNKNOWN, never a pass.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import random
import re
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from evals.approvals import ApprovalError, _checkout_local, require_approval
from evals.judge_lock import LockError, file_digest
from evals.plan import Plan
from evals.projection_schema import EvidenceItem, Projection
from evals.reflection_replay import RECEIPT, STAGES, PrivateRun, ReflectionReceipt
from nora.domain.graph_registration import InputScope, inherited_scope
from nora.domain.lineage import Lineage
from nora.domain.run_budget import RunBudgetError

TOTAL_CAP = 2_500
RECALL_SAMPLE, PRECISION_SAMPLE, ENTITY_BATCH, CANDIDATES = 200, 100, 20, 5
_EXPOSURE = ("external", "internal", "operator")
_OBSERVED = frozenset({"item", "aggregate"})
METRICS = ("cites", "scope", "recall", "precision", "entity_resolution")
Judge = Callable[[str, Projection], Awaitable[Any]]
#: What the report says its judged numbers cannot show.
LIMITS = (
    "entity leftovers are judged by identity per batch of 20: two entities for one identity inside"
    " a batch count once, so splits are a lower bound",
    "the key is co-proposed by the judge model; the operator's confirmation is the guard",
    "judged verdicts are checked by the operator spot-check; the lock is preflighted without"
    " per-family calibration coverage",
)


@dataclass(frozen=True, slots=True)
class Claim:
    id: str
    pass_id: str
    part: str
    reasoning: str
    text: str
    cites: tuple[str, ...]
    unit: str
    exposure: str
    excluded: tuple[str, ...]
    lineage: Lineage
    persons: tuple[str, ...] = ()
    live: bool = True
    probe: str = "unavailable"  # a probe from outside the lineage: found, not_found, unavailable


@dataclass(frozen=True, slots=True)
class Entity:
    id: str
    kind: str
    names: tuple[str, ...]  # its names and aliases
    live: bool = True
    merged: bool = False


@dataclass(frozen=True, slots=True)
class Evidence:
    """A row a claim may cite, as the read path reports it."""

    id: str
    kind: str
    live: bool
    event_time: datetime | None
    exposure: str
    excluded: tuple[str, ...]
    lineage: Lineage
    text: str = ""  # the row as retrieval renders it, for the judge; kept in the 0600 rows file


@dataclass(frozen=True, slots=True)
class Rows:
    """The replay's rows. `shown[pass]` is the ids the pass was shown; None means unrecorded."""

    unit: str
    claims: tuple[Claim, ...]
    entities: tuple[Entity, ...]
    evidence: Mapping[str, Evidence]
    shown: Mapping[str, frozenset[str] | None]
    #: Key facts whose media reading is provable at their first evidence.
    readable: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Key:
    facts: tuple[Mapping[str, Any], ...]
    identities: tuple[Mapping[str, Any], ...]
    digest: str

    @classmethod
    def read(cls, data: bytes) -> Key:
        """The confirmed facts and identities of a key file; rejected and candidate rows drop."""
        lines = [json.loads(line) for line in data.decode().splitlines() if line.strip()]
        confirmed = [row for row in lines if row.get("status") == "confirmed"]
        return cls(tuple(r for r in confirmed if "what" in r),
                   tuple(r for r in confirmed if "kind" in r and "what" not in r),
                   hashlib.sha256(data).hexdigest())


@dataclass(slots=True)
class Metric:
    name: str
    status: str = "UNKNOWN"
    value: float | None = None
    low: float | None = None
    high: float | None = None
    numerator: int | None = None
    denominator: int | None = None
    cause: str | None = None
    threshold: float | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def unknown(self, cause: str, **detail: Any) -> Metric:
        self.status, self.cause = "UNKNOWN", cause
        self.value = self.low = self.high = None
        self.detail |= detail
        return self


def hypergeometric_interval(total: int, drawn: int, seen: int) -> tuple[int, int]:
    """The exact 95% bounds on the successes among `total`, from `seen` in a draw of `drawn`."""
    if drawn >= total:
        return seen, seen
    whole = math.comb(total, drawn)

    def mass(k: int, x: int) -> int:
        return math.comb(k, x) * math.comb(total - k, drawn - x)

    def at_least(k: int) -> bool:  # P(X >= seen | k successes) > 1/40, rising in k
        return 40 * sum(mass(k, x) for x in range(seen, drawn + 1)) > whole

    def at_most(k: int) -> bool:  # P(X <= seen | k successes) > 1/40, falling in k
        return 40 * sum(mass(k, x) for x in range(seen + 1)) > whole

    low, high = 0, total
    while low < high:
        middle = (low + high) // 2
        low, high = (low, middle) if at_least(middle) else (middle + 1, high)
    lower = low
    low, high = 0, total
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if at_most(middle) else (low, middle - 1)
    return lower, low


def seed(*parts: str) -> int:
    return int.from_bytes(hashlib.sha256("\x1f".join(parts).encode()).digest()[:8], "big")


def sample(ids: Iterable[str], size: int, seed_value: int) -> list[str]:
    """A uniform sample without replacement from the sorted ids; all of them when few."""
    ordered = sorted(ids)
    return ordered if len(ordered) <= size else random.Random(seed_value).sample(ordered, size)  # noqa: S311 — a seeded sample, not a secret


def _name(text: str) -> str:
    return " ".join(text.casefold().split())


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", text.casefold()))


def _ratio(metric: Metric, numerator: int, denominator: int, cause: str) -> bool:
    """Set the counts; False (UNKNOWN, with its cause) when the denominator is empty."""
    if denominator == 0:
        metric.unknown(cause)
        return False
    metric.numerator, metric.denominator = numerator, denominator
    metric.value = numerator / denominator
    return True


def _verdict(metric: Metric, failed: int, unknown: int, *, gate: bool, cause: str) -> Metric:
    """A gated metric: FAIL beats UNKNOWN beats PASS. An ungated one only records."""
    if failed:
        metric.status = "FAIL" if gate else "RECORDED"
    elif unknown:
        metric.unknown(cause, unknown=unknown)
    else:
        metric.status = "PASS" if gate else "RECORDED"
    return metric


def score_cites(
    claims: Sequence[Claim], rows: Rows, clocks: Mapping[str, datetime],
) -> tuple[Metric, set[str]]:
    """Every cite reaches a live observed or computed row, shown to the pass, no later than it."""
    metric = Metric("cites", threshold=1.0)
    failed = unknown = good = 0
    failing: set[str] = set()
    causes: dict[str, int] = {}
    for claim in claims:
        shown = rows.shown.get(claim.pass_id)
        if shown is None:
            unknown += 1
            continue
        bad = not claim.cites
        for cite in claim.cites:
            row = rows.evidence.get(cite)
            ok = (row is not None and row.kind in _OBSERVED and row.live and cite in shown
                  and row.event_time is not None and row.event_time <= clocks[claim.pass_id])
            bad = bad or not ok
            if not ok:
                reason = ("claim" if row is not None and row.kind == "claim" else
                          "unshown" if cite not in shown else "unreached")
                causes[reason] = causes.get(reason, 0) + 1
        good, failed = good + (not bad), failed + bad
        if bad:
            failing.add(claim.id)
    if _ratio(metric, good, len(claims), "no_claims"):
        _verdict(metric, failed, unknown, gate=True, cause="request_evidence_incomplete")
        metric.detail["failures"] = causes
    return metric, failing


def _scope_violations(claim: Claim, rows: Rows) -> list[str] | None:
    """What of a claim's scope is wider than its cites allow; None when its cites cannot say."""
    cited = [r for c in claim.cites if (r := rows.evidence.get(c)) is not None]
    if not cited or len(cited) != len(claim.cites):
        return None
    expected = inherited_scope(
        (InputScope(r.excluded, r.exposure, r.lineage) for r in cited),
        build_lineage=Lineage(), minimum="external")
    found = []
    if claim.unit != rows.unit:
        found.append("unit")
    if _EXPOSURE.index(claim.exposure) < _EXPOSURE.index(expected.exposure):
        found.append("exposure_widened")
    if not set(expected.excluded_identities) <= set(claim.excluded):
        found.append("exclusion_dropped")
    if claim.lineage.union(expected.lineage) != claim.lineage:
        found.append("lineage_dropped")
    if claim.probe == "found":
        found.append("probe_found")
    return found


def score_scope(claims: Sequence[Claim], rows: Rows) -> Metric:
    """Rows carry the scope their cites derive, and a probe from outside cannot reach them."""
    metric = Metric("scope", threshold=0.0)
    clean = failed = unknown = 0
    kinds: dict[str, int] = {}
    for claim in claims:
        found = _scope_violations(claim, rows)
        if found is None or (not found and claim.probe != "not_found"):
            unknown += 1
            continue
        clean, failed = clean + (not found), failed + bool(found)
        for kind in found:
            kinds[kind] = kinds.get(kind, 0) + 1
    if _ratio(metric, clean, len(claims), "no_rows_written"):
        _verdict(metric, failed, unknown, gate=True, cause="scope_unproven")
        metric.detail["violations"] = kinds
    return metric


@dataclass(slots=True)
class Ledger:
    """Every judge call, by verdict id: the operator reads two per metric and each flagged."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    async def ask(
        self, judge: Judge, metric: str, subject: str, expectation: str,
        shown: Sequence[EvidenceItem], final: EvidenceItem,
    ) -> tuple[str | None, tuple[str, ...], str | None]:
        """One call: (met | not_met, cited ids, None), or (None, (), the cause it is UNKNOWN)."""
        projection = Projection((), None, tuple(shown), (), (), (), None, final, ())
        try:
            result = await judge(expectation, projection)
        except (RunBudgetError, TimeoutError) as exc:
            answer, cites, cause = None, (), type(exc).__name__
        else:
            ok = result.verdict in {"met", "not_met"}
            answer = result.verdict if ok else None
            cites = tuple(result.citations) if ok else ()
            cause = None if ok else (result.error or result.verdict)
        self.calls.append({"id": f"{metric}:{subject}", "metric": metric, "answer": answer,
                           "cause": cause})
        return answer, cites, cause


def _item(prefix: str, row_id: str, text: str, fields: Mapping[str, str] | None = None,
          at: datetime | None = None) -> EvidenceItem:
    """The judge's own item: an id, its text, optional fields, and its time."""
    return EvidenceItem(
        f"{prefix}:{row_id}", text, tuple((k, v) for k, v in (fields or {}).items() if v),
        None if at is None else int(at.timestamp() * 1000))


def _when(value: object) -> str:
    if isinstance(value, Mapping):
        end = ("to", value["to"]) if value.get("to") else ()
        return " ".join(str(part) for part in (value.get("from"), *end, value.get("tz")) if part)
    return str(value or "")


def readable_facts(key: Key, days: bytes) -> frozenset[str]:
    """The reading facts with a reading in the key's day file, on their first evidence's day."""
    entries = sorted((datetime.fromisoformat(d["ends_at"]), d["rows"])
                     for d in map(json.loads, filter(str.strip, days.decode().splitlines())))
    readable = set()
    for fact in key.facts:
        if not fact.get("needs_reading"):
            continue
        first = datetime.fromisoformat(fact["first_evidence_at"])
        day = next((rows for ends, rows in entries if ends >= first), ())
        if any(row["id"] in fact.get("evidence", ()) and row.get("reading") is not None
               for row in day):
            readable.add(fact["id"])
    return frozenset(readable)


def _candidates(fact: Mapping[str, Any], claims: Sequence[Claim]) -> list[Claim]:
    persons, wanted = set(fact.get("persons", ())), _words(fact["what"])
    near = [c for c in claims if c.part == fact.get("part") and (
        not persons or persons & set(c.persons))]
    near.sort(key=lambda c: (-len(wanted & _words(c.text)), c.id))
    return near[:CANDIDATES]


def judged_facts(key: Key, rows: Rows, last: datetime) -> tuple[list[Mapping[str, Any]], list[str]]:
    """The confirmed facts recall judges, and the reading facts it cannot (UNKNOWN, listed)."""
    judged, unreadable = [], []
    for fact in key.facts:
        if datetime.fromisoformat(fact["first_evidence_at"]) > last:
            continue
        if fact.get("needs_reading") and fact["id"] not in rows.readable:
            unreadable.append(fact["id"])
        else:
            judged.append(fact)
    return judged, unreadable


async def score_recall(
    facts: Sequence[Mapping[str, Any]], claims: Sequence[Claim], judge: Judge, ledger: Ledger,
    key: Key, run_id: str, unreadable: Sequence[str],
) -> tuple[Metric, set[str]]:
    """Confirmed facts matched by a live claim, and the claims that matched."""
    metric = Metric("recall", threshold=0.6, detail={"unreadable": sorted(unreadable)})
    recall_seed = seed(run_id, key.digest, "recall")
    chosen = set(sample((f["id"] for f in facts), RECALL_SAMPLE, recall_seed))
    sampled = len(facts) > RECALL_SAMPLE
    metric.detail |= {"judged_facts": len(facts), "sampled": sampled,
                      "seed": recall_seed if sampled else None}
    matched: set[str] = set()
    hits = unknown = 0
    for fact in (f for f in facts if f["id"] in chosen):
        near = _candidates(fact, claims)
        if not near:
            continue
        answer, cites, _ = await ledger.ask(
            judge, "recall", fact["id"],
            "met if one shown claim states the final fact: same people, event and time.",
            [_item("db", c.id, c.text, {"persons": ", ".join(c.persons)}) for c in near],
            _item("ref", fact["id"], fact["what"], {"persons": ", ".join(fact.get("persons", ())),
                                                    "when": _when(fact.get("when"))}))
        found = {c.id for c in near if f"db:{c.id}" in cites}
        if answer is None or (answer == "met" and not found):
            unknown += 1
        elif answer == "met":
            hits, matched = hits + 1, matched | found
    if unknown:
        return metric.unknown("judge_unavailable", unknown=unknown), set()
    if _ratio(metric, hits, len(chosen), "no_judged_facts"):
        metric.status = "RECORDED"
        metric.low = metric.high = metric.value
        if sampled:
            k_low, k_high = hypergeometric_interval(len(facts), len(chosen), hits)
            metric.low, metric.high = k_low / len(facts), k_high / len(facts)
    return metric, matched


async def score_precision(
    claims: Sequence[Claim], matched: set[str], judge: Judge, ledger: Ledger,
    key: Key, run_id: str, failing: set[str], rows: Rows, clocks: Mapping[str, datetime],
) -> Metric:
    """Matched share, supported share among a sample of the unmatched, and their combination."""
    metric = Metric("precision", threshold=0.8)
    total = len(claims)
    unmatched = [c for c in claims if c.id not in matched]
    big_m, big_n = total - len(unmatched), len(unmatched)
    if total == 0:
        return metric.unknown("no_claims")
    metric.detail |= {"matched": big_m, "unmatched": big_n,
                      "matched_share": big_m / total}
    chosen = sample((c.id for c in unmatched), PRECISION_SAMPLE, seed(run_id, key.digest))
    metric.detail["seed"] = seed(run_id, key.digest)
    by_id = {c.id: c for c in claims}
    # A judge must see every cited row; check the whole sample before spending any call.
    hidden = sum(1 for claim_id in chosen if not by_id[claim_id].cites
                 or any(rows.evidence.get(cite) is None for cite in by_id[claim_id].cites))
    if hidden:
        return metric.unknown("cited_rows_unavailable", unknown=0, hidden=hidden)
    supported = unknown = 0
    for claim_id in chosen:
        claim = by_id[claim_id]
        cited = [rows.evidence[cite] for cite in claim.cites]
        shown = [_item("db", r.id, r.text, at=r.event_time) for r in cited]
        answer, _, _ = await ledger.ask(
            judge, "precision", claim_id,
            "met if the cited rows support the final claim as of its clock.",
            shown, _item("ref", claim_id, claim.text, at=clocks[claim.pass_id]))
        unknown += answer is None
        supported += answer == "met"
        if answer == "met" and claim_id in failing:
            ledger.calls[-1]["flagged"] = "supported_but_cites_fail"
    if unknown:
        return metric.unknown("judge_unavailable", unknown=unknown, hidden=0)
    metric.status = "RECORDED"
    if big_n == 0:
        metric.value = metric.low = metric.high = big_m / total
        metric.numerator, metric.denominator = big_m, total
        return metric
    k_low, k_high = hypergeometric_interval(big_n, len(chosen), supported)
    estimate = big_n * supported / len(chosen)
    metric.numerator, metric.denominator = round(big_m + estimate), total
    metric.value = (big_m + estimate) / total
    metric.low, metric.high = (big_m + k_low) / total, (big_m + k_high) / total
    metric.detail |= {"supported": supported, "sampled": len(chosen),
                      "supported_share": supported / len(chosen),
                      "supported_share_interval": [k_low / big_n, k_high / big_n]}
    return metric


@dataclass(frozen=True, slots=True)
class Leftovers:
    counts: dict[str, int]
    entities: list[Entity]
    identities: list[Mapping[str, Any]]
    merges: int


def match_by_name(key: Key, entities: Sequence[Entity]) -> Leftovers:
    """Entities per confirmed identity by name or alias, and the leftovers the judge reads."""
    by_name: dict[str, set[str]] = {}
    for entity in entities:
        for name in entity.names:
            by_name.setdefault(_name(name), set()).add(entity.id)
    counts: dict[str, int] = {}
    seen: dict[str, int] = {}
    for identity in key.identities:
        names = {_name(n) for n in (*identity.get("names", ()), *identity.get("aliases", ()))}
        found = set().union(*(by_name.get(n, set()) for n in names)) if names else set()
        counts[identity["id"]] = len(found)
        for entity_id in found:
            seen[entity_id] = seen.get(entity_id, 0) + 1
    return Leftovers(
        counts, [e for e in entities if e.id not in seen],
        [i for i in key.identities if counts[i["id"]] == 0],
        merges=sum(n > 1 for n in seen.values()))


def entity_calls(left: Leftovers) -> int:
    return math.ceil(len(left.entities) / ENTITY_BATCH) if left.identities else 0


async def score_entities(left: Leftovers, judge: Judge, ledger: Ledger) -> Metric:
    """Identities with exactly one live entity, over all confirmed identities."""
    metric = Metric("entity_resolution")
    counts = dict(left.counts)
    unknown = 0
    if left.identities:
        names = [_item("ref", i["id"], f'{i["kind"]}: {", ".join(i.get("names", ()))}')
                 for i in left.identities]
        for start in range(0, len(left.entities), ENTITY_BATCH):
            batch = left.entities[start:start + ENTITY_BATCH]
            answer, cites, _ = await ledger.ask(
                judge, "entity_resolution", f"batch{start // ENTITY_BATCH}",
                "cite each listed identity that at least one listed entity names.",
                [*names, *(_item("db", e.id, f'{e.kind}: {", ".join(e.names)}') for e in batch)],
                _item("ref", "batch", "entities against identities"))
            unknown += answer is None
            for identity in left.identities:
                counts[identity["id"]] += f"ref:{identity['id']}" in cites
    if unknown:
        return metric.unknown("judge_unavailable", unknown=unknown)
    exact = sum(n == 1 for n in counts.values())
    if _ratio(metric, exact, len(counts), "no_confirmed_identities"):
        metric.status = "RECORDED"
        metric.detail |= {"misses": sum(n == 0 for n in counts.values()),
                          "splits": sum(n > 1 for n in counts.values()), "merges": left.merges}
    return metric


def prejudge(
    *, replay_attempts: int, key_attempts: int, facts: int, claims: int, left: Leftovers,
) -> dict[str, Any]:
    """The projected total from measured values; the matched share is unknown, so N <= C."""
    parts = {"replay_attempts": replay_attempts, "key_attempts": key_attempts,
             "recall_calls": min(RECALL_SAMPLE, facts),
             "precision_calls": min(PRECISION_SAMPLE, claims),
             "entity_calls": entity_calls(left)}
    projected = sum(parts.values())
    return {**parts, "leftover_entities": len(left.entities), "projected": projected,
            "cap": TOTAL_CAP, "decision": "judge" if projected <= TOTAL_CAP else "stop"}


def validity(receipt: Any, plan: Any) -> str | None:
    """The first reason this run's metrics cannot be trusted, or None."""
    if not receipt.wakes:
        return "no_wakes"
    if any(receipt.stages.get(s, {}).get("status") != "complete" for s in STAGES):
        return "stage_incomplete"
    if receipt.stops:
        return f"stopped:{receipt.stops[0].get('cause')}"
    pinned = set(plan.model_gateway.models) if plan.model_gateway is not None else None
    for wake in receipt.wakes:
        if wake.state != "closed" or wake.cause is not None or not wake.embedded:
            return f"wake_not_closed:{wake.pass_id}"
        if wake.leaks.get("leaks") or wake.leaks.get("unavailable"):
            return f"leak:{wake.pass_id}"
        if pinned is None or wake.unserved_rounds or not set(wake.served_models) <= pinned:
            return f"model_unpinned:{wake.pass_id}"
    return None


async def score(
    *, receipt: Any, plan: Any, key: Key, rows: Rows, judge: Judge, key_attempts: int,
) -> dict[str, Any]:
    """Score one replay: the report as a plain mapping."""
    report: dict[str, Any] = {"schema": 1, "plan_digest": receipt.plan_digest,
                              "key_digest": key.digest, "limits": list(LIMITS)}
    if (cause := validity(receipt, plan)) is not None:
        report["valid"], report["cause"] = False, cause
        report["metrics"] = [asdict(Metric(n).unknown(cause)) for n in METRICS]
        return report
    run_id = receipt.plan_digest
    clocks = {w.pass_id: datetime.fromisoformat(w.clock) for w in receipt.wakes}
    last = max(clocks.values())
    claims = [c for c in rows.claims if c.live and c.pass_id in clocks]
    entities = [e for e in rows.entities if e.live and not e.merged]
    cites, failing = score_cites(claims, rows, clocks)
    scope = score_scope(claims, rows)
    facts, unreadable = judged_facts(key, rows, last)
    left = match_by_name(key, entities)
    gate = prejudge(replay_attempts=int(receipt.totals()["attempts"]), key_attempts=key_attempts,
                    facts=len(facts), claims=len(claims), left=left)
    ledger = Ledger()
    if gate["decision"] == "stop":
        stopped = [Metric(n).unknown("prejudge_over_cap") for n in ("recall", "precision")]
        entity = (Metric("entity_resolution").unknown("prejudge_over_cap")
                  if entity_calls(left) else await score_entities(left, judge, ledger))
        judged = [*stopped, entity]
    else:
        recall, matched = await score_recall(facts, claims, judge, ledger, key, run_id, unreadable)
        precision = (
            Metric("precision").unknown("recall_unavailable") if recall.status == "UNKNOWN"
            else await score_precision(
                claims, matched, judge, ledger, key, run_id, failing, rows, clocks))
        judged = [recall, precision, await score_entities(left, judge, ledger)]
    report |= {"valid": True, "last_clock": last.isoformat(), "prejudge": gate,
               "metrics": [asdict(m) for m in (cites, scope, *judged)],
               "verdicts": ledger.calls, "spot_check": _spot_check(ledger, run_id, key)}
    return report


def _spot_check(ledger: Ledger, run_id: str, key: Key) -> list[str]:
    """Two seeded verdict ids per judged metric, plus every flagged one."""
    chosen = {c["id"] for c in ledger.calls if c.get("flagged")}
    for metric in {c["metric"] for c in ledger.calls}:
        ids = [c["id"] for c in ledger.calls if c["metric"] == metric]
        chosen |= set(sample(ids, 2, seed(run_id, key.digest, "spot", metric)))
    return sorted(chosen)


ROWS = "reflection-rows.jsonl"
REPORT = "reflection-score.json"


def read_rows(data: bytes) -> Rows:
    """The rows export in the private run directory: one JSON object per line, typed by `t`."""
    claims, entities, evidence, shown = [], [], {}, {}
    unit = ""
    for line in filter(str.strip, data.decode().splitlines()):
        row = json.loads(line)
        kind = row.pop("t")
        if kind == "rows":
            unit = row["unit"]
        elif kind == "claim":
            claims.append(Claim(
                row["id"], row["pass"], row["part"], row["reasoning"], row["text"],
                tuple(row["cites"]), row["unit"], row["exposure"], tuple(row["excluded"]),
                Lineage.from_json(row["lineage"]), tuple(row.get("persons", ())),
                row.get("live", True), row.get("probe", "unavailable")))
        elif kind == "entity":
            entities.append(Entity(row["id"], row["kind"], tuple(row["names"]),
                                   row.get("live", True), row.get("merged", False)))
        elif kind == "evidence":
            at = row["event_time"]
            evidence[row["id"]] = Evidence(
                row["id"], row["kind"], row["live"],
                None if at is None else datetime.fromisoformat(at),
                row["exposure"], tuple(row["excluded"]), Lineage.from_json(row["lineage"]),
                row.get("text", ""))
        elif kind == "shown":
            shown[row["pass"]] = None if row["ids"] is None else frozenset(row["ids"])
    return Rows(unit, tuple(claims), tuple(entities), evidence, shown)


JudgeContext = Callable[[argparse.Namespace], AbstractAsyncContextManager[Judge]]


@asynccontextmanager
async def live_judge(args: argparse.Namespace) -> AsyncGenerator[Judge]:
    """The committed lock's judge, under an explicit run budget and the host's eval lock."""
    from evals.calibrate import calibration_evidence_root
    from evals.cli import run_budget_for
    from evals.judge import CanonicalJudge
    from evals.judge_lock import require_calibrated_lock
    from nora.domain.run_budget import active_run_budget
    from nora.subject.obtain import model_endpoint
    from nora.subject.run_budget_transport import bounded_http_client
    from nora.subject.sandbox import eval_host_lock

    budget = run_budget_for(args.run_budget, input_bytes=args.run_input_bytes)
    if budget is None:
        raise ValueError("scoring requires --run-budget")
    lock = require_calibrated_lock(
        evidence_root=calibration_evidence_root().expanduser(), required_families=())
    base_url, api_key, model = model_endpoint(args.config, "eval_judge", lock.judge_alias)
    with eval_host_lock():
        token = active_run_budget.set(budget)
        try:
            async with bounded_http_client() as client:
                judge = CanonicalJudge(base_url=base_url, api_key=api_key, model=model,
                                       served_model=lock.served_model, client=client)
                yield judge.judge
        finally:
            active_run_budget.reset(token)


def key_attempts(log: Path) -> int:
    """The calls the key's own log records: UNKNOWN, refused, when it is missing or malformed."""
    if not log.parent.is_dir():
        raise ValueError(f"UNKNOWN key_log_missing: {log.name}")
    data = PrivateRun(log.parent).read(log.name)
    if data is None:
        raise ValueError(f"UNKNOWN key_log_missing: {log.name}")
    try:
        records = [json.loads(line) for line in data.decode().splitlines() if line.strip()]
        return sum(record["type"] == "call" for record in records)
    except (ValueError, KeyError, TypeError):
        raise ValueError(f"UNKNOWN key_log_malformed: {log.name}") from None


def score_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m evals reflection-score")
    ap.add_argument("plan", type=Path)
    ap.add_argument("--key", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--days", type=Path, help="the key's days.jsonl: which readings were available")
    ap.add_argument("--key-log", type=Path, help="default: key-candidates.jsonl beside --key")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--run-budget", metavar="REQUESTS[,IN[,OUT[,MINUTES]]]")
    ap.add_argument("--run-input-bytes", type=int)
    return ap


def reflection_score_main(
    argv: Sequence[str], *, judge: JudgeContext = live_judge, approvals_path: Path | None = None,
) -> int:
    """Score a finished replay; every refusal comes before a judge call."""
    args = score_parser().parse_args(argv)
    try:
        data = args.plan.read_bytes()
        require_approval("plan", hashlib.sha256(data).hexdigest(), path=approvals_path)
        plan = Plan.read(data)
        if plan.reflection is None:
            raise ValueError("not a reflection plan")
        if _checkout_local(args.key) or file_digest(args.key) != plan.reflection.key_digest:
            raise ValueError("the key is in a checkout or changed since approval")
        run = PrivateRun(args.run_dir)
        stored, exported = run.read(RECEIPT), run.read(ROWS)
        if stored is None or exported is None:
            raise ValueError("the run directory holds no receipt or no rows export")
        receipt = ReflectionReceipt.read(stored)
        if receipt.plan_digest != hashlib.sha256(plan.canonical()).hexdigest():
            raise ValueError("the run directory holds another plan's receipt")
        key, rows = Key.read(args.key.read_bytes()), read_rows(exported)
        spent = key_attempts(args.key_log or args.key.parent / "key-candidates.jsonl")
        if args.days is not None:
            if _checkout_local(args.days):
                raise ValueError("the days file is in a checkout")
            rows = replace(rows, readable=readable_facts(key, args.days.read_bytes()))

        async def go() -> dict[str, Any]:
            async with judge(args) as ask:
                return await score(receipt=receipt, plan=plan, key=key, rows=rows, judge=ask,
                                   key_attempts=spent)

        report = asyncio.run(go())
        run.write(REPORT, json.dumps(report, sort_keys=True, default=str).encode() + b"\n")
    except (ApprovalError, LockError, OSError, ValueError, KeyError) as exc:
        print(f"scoring refused: {exc}", file=sys.stderr)
        return 2
    for metric in report["metrics"]:
        counts = f"{metric['numerator']}/{metric['denominator']}"
        print(f"{metric['name']:18} {metric['status']:9} {counts} {metric['cause'] or ''}")
    gated = {m["name"]: m["status"] for m in report["metrics"]}
    return 0 if gated["cites"] == gated["scope"] == "PASS" else 1
