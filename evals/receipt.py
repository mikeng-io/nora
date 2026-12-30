"""Private run receipts derived from the plan, measured trials and captured wire events."""

from __future__ import annotations

import hashlib
import os
import stat
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from tempfile import mkdtemp
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict

from evals.approvals import _checkout_local
from evals.case import Case
from evals.checks import EMPTY_GRAPH_WINDOW
from evals.outcome import ERROR, PASS, UNKNOWN, UNMEASURED
from evals.plan import Plan, canonical_bytes, case_version
from evals.receipt_integrity import receipt_content_id
from evals.rollup import execution_error, unresolved_world_response
from nora.subject.sandbox_index import COVERAGE_FLOOR
from nora.subject.window_mark import NOT_REPLAYED_KINDS

if TYPE_CHECKING:
    from evals.runner import Trial

USAGE = (
    "requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
    "latency_ms", "external_calls", "db_read_ms",
)


#: The validity reason of a trial whose case searches media the sandbox could not embed.
MEDIA_INPUT_UNREACHABLE = "media_input_unreachable"
IndexCoverage = Mapping[str, Mapping[str, int]]


class RecordedTrial(NamedTuple):
    id: str
    corpus: str
    case: Case
    result: Trial


class ReplaySource(TypedDict):
    replay: int
    sha256: str


def replay_sources(events: Sequence[dict[str, Any]]) -> tuple[ReplaySource, ...]:
    """Keep only source row identities and digests from declared replay input."""
    return tuple({"replay": data["replay"], "sha256": data["sha256"]}
                 for row in events if row["kind"] == "stimulus.started"
                 and "replay" in (data := row["input"]))


def subject_identities(events: Sequence[dict[str, Any]]) -> set[str | None]:
    """The models that served the subject's successful calls; None where one went unnamed."""
    finished = {row["transport_attempt_id"] for row in events
                if row["kind"] == "transport_finished" and not row.get("error_type")}
    served: set[str | None] = set()
    for row in events:
        if (row["kind"] != "transport_response" or row.get("model_role") == "judge"
                or row.get("transport_attempt_id") not in finished
                or not 200 <= row["status"] < 300):
            continue
        value = row.get("served_model")
        served.add(value if isinstance(value, str) and value.strip() else None)
    return served


def model_error(events: Sequence[dict[str, Any]]) -> bool:
    """Whether a model call failed for good: the trial measured a broken subject."""
    return any(row["kind"] == "call_finished" and row.get("error_type") and not row.get("retry")
               for row in events)


def checkpoint_source(events: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The replay checkpoint a trial cloned, including its generation when available."""
    found = [{key: row[key] for key in ("name", "build", "run", "instant_ms")}
             | ({"generation": row["generation"]} if row.get("generation") else {})
             for row in events if row["kind"] == "trial.checkpoint"]
    return found[-1] if found else None


def index_coverage(events: Sequence[dict[str, Any]]) -> IndexCoverage | None:
    """The trial's graph-search index coverage per `table_name`, from `index.restored`."""
    found = [row["kinds"] for row in events
             if row["kind"] == "index.restored" and isinstance(row.get("kinds"), dict)]
    return found[-1] if found else None


def not_replayed_kinds(events: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    """Stimulus kinds a window run recorded as not replayed, in stable first-seen order."""
    seen: list[str] = []
    for row in events:
        raw = (
            row.get("not_replayed")
            if row.get("kind") in ("window.marked", "window.not_replayed")
            else (row.get("receipt") or {}).get("not_replayed")
            if row.get("kind") == "stimulus.settled" and isinstance(row.get("receipt"), dict)
            else None
        )
        if isinstance(raw, list):
            for kind in raw:
                if isinstance(kind, str) and kind and kind not in seen:
                    seen.append(kind)
    return tuple(seen)


def uses_media_search(case: Case) -> bool:
    """Whether `requires` or a `tools` check's `all`/`any` route names `media_search`."""
    routes = (row.spec.get(key) or () for row in case.expect if row.check == "tools"
              for key in ("all", "any"))
    return "media_search" in case.requires or any("media_search" in route for route in routes)


def media_gap(case: Case, coverage: IndexCoverage | None) -> bool:
    """A media-search case on an index short of media input or of usable media vectors.

    Unusable rows are neither searchable nor in the usable denominator.
    """
    media = (coverage or {}).get("media_item") or {}
    usable = sum(media.get(key, 0) for key in ("embedded", "owed", "given_up"))
    short = usable > 0 and media.get("embedded", 0) / usable < COVERAGE_FLOOR
    return uses_media_search(case) and (media.get("input_unreachable", 0) > 0 or short)


def _measured(raw: object) -> int | None:
    return raw if type(raw) is int and raw >= 0 else None


def _sum(values: Iterable[int | None]) -> int | None:
    total = 0
    for value in values:
        if value is None:
            return None
        total += value
    return total


def wire_usage(events: Sequence[dict[str, Any]]) -> dict[str, int | None]:
    """Read physical model attempts and usage without assuming a missing counter is zero."""
    attempts = set()
    responses, finished = {}, {}
    for row in events:
        attempt = row.get("transport_attempt_id")
        if row["kind"] == "transport_started":
            attempts.add(attempt)
        elif row["kind"] == "transport_response" and isinstance(
                usage := row["response"].get("usage"), dict):
            responses[attempt] = usage
        elif row["kind"] == "transport_finished":
            finished[attempt] = row
    out: dict[str, int | None] = dict.fromkeys(USAGE)
    if not attempts:
        return out
    out["requests"] = len(attempts)

    def token_usage(attempt: str, field: str, *, detail: str | None = None) -> int | None:
        if attempt not in finished or finished[attempt].get("error_type"):
            return None
        usage = responses.get(attempt, {})
        if detail:
            usage = usage.get(detail)
        return _measured(usage.get(field)) if isinstance(usage, dict) else None

    out["input_tokens"] = _sum(token_usage(key, "prompt_tokens") for key in attempts)
    out["output_tokens"] = _sum(token_usage(key, "completion_tokens") for key in attempts)
    out["cache_read_tokens"] = _sum(token_usage(
        key, "cached_tokens", detail="prompt_tokens_details") for key in attempts)
    out["cache_write_tokens"] = _sum(token_usage(
        key, "cache_write_tokens", detail="prompt_tokens_details") for key in attempts)
    latency_ns = _sum(_measured(finished.get(key, {}).get("latency_ns")) for key in attempts)
    out["latency_ms"] = None if latency_ns is None else latency_ns // 1_000_000
    return out


#: A story whose case expects nothing: it ran whole, and nobody has said if what came is right.
PLAYED_NOT_JUDGED = "played, not judged"


def unmeasured(reason: str | None) -> bool:
    """Exclude trials with no measurement from case statistics and comparisons."""
    return reason is not None and (
        reason.startswith("judge_unavailable:")
        or reason in {MEDIA_INPUT_UNREACHABLE, EMPTY_GRAPH_WINDOW, PLAYED_NOT_JUDGED}
    )


def trial_axes(trial: Trial) -> tuple[str, str]:
    """Execution and validity shared by receipt reporting and smoke control."""
    if trial.unmeasured is not None and not trial.projections and not trial.error:
        return UNKNOWN, UNKNOWN  # never started: its case had stopped
    execution = PASS
    validity = PASS
    if trial.error or not trial.projections or any(
            execution_error(item) for projection in trial.projections for item in projection.did):
        execution, validity = ERROR, UNKNOWN
    elif trial.verdict == ERROR:
        validity = ERROR
    elif not trial.window and any(unresolved_world_response(item)
             for projection in trial.projections for item in projection.happened):
        validity = UNKNOWN
    if trial.subject_identity_error is not None:
        return execution, ERROR
    if trial.unmeasured not in (None, PLAYED_NOT_JUDGED) and validity == PASS:
        validity = UNKNOWN
    return execution, validity


def _trial_row(record: RecordedTrial) -> dict[str, Any]:
    trial = record.result
    execution, validity = trial_axes(trial)
    row: dict[str, Any] = {
        "id": record.id, "corpus": record.corpus,
        "execution": execution, "validity": validity,
        "behavior": UNMEASURED if trial.unmeasured == PLAYED_NOT_JUDGED else trial.verdict,
        "usage": {key: trial.usage.get(key) for key in USAGE},
        "subject_served_models": list(trial.subject_served_models),
    }
    if trial.case_id is not None:
        row["case_id"] = trial.case_id
    if (reason := trial.subject_identity_error or trial.unmeasured) is not None:
        row["validity_reason"] = reason
    if trial.index_coverage is not None:
        row["index_coverage"] = {
            kind: dict(counts) for kind, counts in trial.index_coverage.items()
        }
    if trial.replays:
        row["replays"] = list(trial.replays)
    if trial.checkpoint is not None:
        row["checkpoint"] = dict(trial.checkpoint)
    if trial.phases is not None:
        row["seconds"] = dict(trial.phases)
    declared = (
        NOT_REPLAYED_KINDS
        if record.case is not None and any(s.window is not None for s in record.case.stimuli)
        else ()
    )
    not_replayed = tuple(dict.fromkeys((*declared, *trial.not_replayed)))
    if not_replayed:
        row["not_replayed"] = list(not_replayed)
    return row


def case_statistics(passed: int, recorded: int, k: int) -> tuple[bool | None, bool | None]:
    """Return pass@k and pass^k when the recorded trials establish them."""
    complete = recorded == k
    pass_at_k = passed > 0 if passed or complete else None
    pass_hat_k = passed == recorded if passed < recorded or complete else None
    return pass_at_k, pass_hat_k


def _case_rows(
    plan: Plan, records: Sequence[RecordedTrial],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    grouped: dict[tuple[str, str], list[RecordedTrial]] = defaultdict(list)
    for record in records:
        grouped[record.corpus, case_version(record.case)].append(record)
    cases, corpora = [], []
    for corpus in plan.corpora:
        case_bounds: list[bool | None] = []
        for identifier in corpus.cases:
            trials = grouped[corpus.corpus, identifier]
            if not trials:
                case_bounds.append(None)
                continue
            case = trials[0].case
            # A trial that measured nothing is never a pass or a failure of its case.
            measured = [row for row in trials if not unmeasured(row.result.unmeasured)]
            passed = sum(row.result.verdict == PASS for row in measured)
            pass_at_k, pass_hat_k = case_statistics(passed, len(measured), corpus.k)
            silence = any(row.check == "outcome" and (
                row.spec.get("is") == "declined_at_admission"
                or str(row.spec.get("is")).startswith("silent:")
            ) for row in case.expect)
            if silence or corpus.bind == "pass^k":
                accepted = pass_hat_k
            elif corpus.bind == "pass@k":
                accepted = pass_at_k
            else:
                majority = 2 * passed > corpus.k
                possible_majority = 2 * (passed + corpus.k - len(measured)) > corpus.k
                accepted = majority if majority == possible_majority else None
            case_bounds.append(accepted)
            cases.append({
                "id": identifier, "corpus": corpus.corpus,
                "group": "counterfactual" if case.counterfactual else "anchored",
                "pass_at_k": pass_at_k, "pass_hat_k": pass_hat_k, **_judge_cohort(trials),
            })
        bound = None if None in case_bounds else True
        if False in case_bounds:
            bound = False
        corpora.append({
            "corpus": corpus.corpus, "k": corpus.k, "bind": corpus.bind, "bound": bound,
        })
    return cases, corpora


def _judge_cohort(records: Sequence[RecordedTrial]) -> dict[str, Any]:
    """The served models behind a case's verdicts, and where its judge stopped it."""
    served = sorted({result.served_model for row in records for result in row.result.judgments
                     if result.error is None and result.served_model})
    # An interrupted sibling may precede the actual judge response in trial order.
    outages = [row for row in records
               if (row.result.unmeasured or "").startswith("judge_unavailable:")]
    stop = next((row for row in outages if row.result.judgments), outages[0] if outages else None)
    stopped = None
    if stop is not None:
        judged = stop.result.judgments
        stopped = {"reason": stop.result.unmeasured, "trial": stop.id,
                   "served_model": judged[-1].served_model if judged else None}
    return {"judge_served_models": served, "stopped": stopped}


class ReceiptDirectory:
    """An owner-only run directory created before diagnostics or case execution."""

    def __init__(self, root: Path) -> None:
        root = root.expanduser()
        if _checkout_local(root / "run-receipt"):
            raise ValueError("receipt path inside a checkout is refused")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("receipt evidence directory must be owned and private")
        self.path = Path(mkdtemp(prefix="run-", dir=root))

    def record_sweep(self, dropped: tuple[str, ...]) -> None:
        """Persist the startup cleanup before the restore diagnostic can run."""
        self._write("registration-sweep.json", canonical_bytes({"dropped": dropped}))

    def _write(self, name: str, data: bytes) -> None:
        fd = os.open(self.path / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())

    def write(
        self, plan: Plan, records: Sequence[RecordedTrial], *,
        restore_check: str, stopped: dict[str, str] | None,
        template_reuse: dict[str, str | bool] | None = None,
    ) -> dict[str, Any]:
        plan_data = plan.canonical()
        trials = [_trial_row(record) for record in records]
        cases, corpora = _case_rows(plan, records)
        receipt = {
            "schema_version": 1,
            "plan_digest": hashlib.sha256(plan_data).hexdigest(),
            "subject_sha": plan.subject_sha, "lock_hash": plan.lock_hash,
            "source_cut": plan.source_cut.model_dump(),
            "validity": {"restore_check": restore_check}, "stopped": stopped,
            "trials": trials, "cases": cases, "corpora": corpora,
            "usage": {key: _sum(row["usage"][key] for row in trials) if trials else None
                      for key in USAGE},
        }
        if plan.revocation_authority is not None:
            receipt["revocation_authority"] = plan.revocation_authority.model_dump()
        if template_reuse is not None:
            receipt["template_reuse"] = template_reuse
        receipt["receipt_id"] = receipt_content_id(receipt)
        for name, data in (("plan.json", plan_data), ("receipt.json", canonical_bytes(receipt))):
            self._write(name, data)
        return receipt
