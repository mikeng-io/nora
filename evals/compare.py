"""Compare verified run evidence without invoking the evaluator."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from evals.case import Bind
from evals.outcome import PASS
from evals.plan import Plan, RevocationAuthority, SourceCut
from evals.receipt import case_statistics, unmeasured
from evals.receipt_integrity import receipt_content_id
from evals.terminal import safe_print as print

CaseKey = tuple[str, str]


class _CaseRow(BaseModel, strict=True):
    id: str
    corpus: str
    group: Literal["anchored", "counterfactual"]
    pass_at_k: bool | None
    pass_hat_k: bool | None


class _TrialRow(BaseModel, strict=True):
    id: str
    corpus: str
    execution: str
    validity: str
    behavior: str
    validity_reason: str | None = None


class _CorpusRow(BaseModel, strict=True):
    corpus: str
    k: int
    bind: Bind


class _Receipt(BaseModel, strict=True):
    schema_version: Literal[1]
    receipt_id: str
    plan_digest: str
    subject_sha: str
    lock_hash: str
    source_cut: SourceCut
    revocation_authority: RevocationAuthority | None = None
    cases: list[_CaseRow]
    trials: list[_TrialRow]
    corpora: list[_CorpusRow]


@dataclass(frozen=True)
class _Arm:
    plan: Plan
    receipt: _Receipt
    planned_cases: set[CaseKey]
    k_by_corpus: dict[str, int]
    cases: dict[CaseKey, _CaseRow]
    trials: dict[CaseKey, dict[str, dict[str, str]]]


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        raise ValueError(f"{path.name} is missing or unreadable") from None


def _load_arm(directory: Path) -> _Arm:
    try:
        payload = json.loads(_read(directory / "receipt.json"))
        receipt = _Receipt.model_validate(payload)
    except (ValidationError, json.JSONDecodeError, UnicodeError):
        raise ValueError("receipt.json is malformed") from None
    data = _read(directory / "plan.json")
    try:
        plan = Plan.read(data)
    except ValueError:
        raise ValueError("plan.json is malformed or noncanonical") from None
    if hashlib.sha256(data).hexdigest() != receipt.plan_digest:
        raise ValueError("plan_digest does not match plan.json")
    if receipt.subject_sha != plan.subject_sha:
        raise ValueError("subject_sha does not match plan.json")
    if receipt_content_id(payload) != receipt.receipt_id:
        raise ValueError("receipt_id does not match receipt contents")

    k_by_corpus = {row.corpus: row.k for row in plan.corpora}
    if ({row.corpus: row.k for row in receipt.corpora} != k_by_corpus
            or len(k_by_corpus) != len(plan.corpora)
            or len(k_by_corpus) != len(receipt.corpora)):
        raise ValueError("corpus k does not match plan.json")
    if receipt.lock_hash != plan.lock_hash:
        raise ValueError("lock_hash does not match plan.json")
    if receipt.source_cut != plan.source_cut:
        raise ValueError("source_cut does not match plan.json")
    if receipt.revocation_authority != plan.revocation_authority:
        raise ValueError("revocation_authority does not match plan.json")

    planned_cases = {(row.corpus, case) for row in plan.corpora for case in row.cases}
    cases = {(row.corpus, row.id): row for row in receipt.cases}
    if len(cases) != len(receipt.cases) or not cases.keys() <= planned_cases:
        raise ValueError("receipt case rows must identify distinct planned cases")
    trials: dict[CaseKey, dict[str, dict[str, str]]] = defaultdict(dict)
    unmeasured_trials: set[tuple[str, str]] = set()
    for row in receipt.trials:
        case, _, number = row.id.rpartition("/")
        key = row.corpus, case
        if key not in cases or not number.isdecimal() or row.id in trials[key]:
            raise ValueError("receipt trial ids must identify distinct trials of recorded cases")
        trials[key][row.id] = {"execution": row.execution, "validity": row.validity,
                               "behavior": row.behavior}
        if unmeasured(row.validity_reason):
            unmeasured_trials.add((row.corpus, row.id))
    for key, row in cases.items():
        recorded = trials.get(key, {})
        k = k_by_corpus[key[0]]
        stopped = any((key[0], name) in unmeasured_trials for name in recorded)
        # Older receipts stored booleans even when the trial prefix was inconclusive,
        # and counted trials that measured nothing.
        if ((len(recorded) < k and row.pass_at_k is not None and row.pass_hat_k is not None)
                or (stopped and (row.pass_at_k is not None or row.pass_hat_k is not None))):
            measured = [trial for name, trial in recorded.items()
                        if (key[0], name) not in unmeasured_trials]
            passed = sum(trial["behavior"] == PASS for trial in measured)
            row.pass_at_k, row.pass_hat_k = case_statistics(passed, len(measured), k)
    return _Arm(plan, receipt, planned_cases, k_by_corpus, cases, trials)


def _check_comparability(left: _Arm, right: _Arm) -> None:
    if left.k_by_corpus != right.k_by_corpus:
        raise ValueError("corpus k mapping differs")
    if left.planned_cases != right.planned_cases:
        raise ValueError("corpus-qualified case versions differ")
    if left.plan.lock_hash != right.plan.lock_hash:
        raise ValueError("lock_hash differs")
    if left.plan.subject_pins != right.plan.subject_pins:
        raise ValueError("subject pins differ")
    left_embedder, right_embedder = left.plan.embedder, right.plan.embedder
    if (left_embedder.fingerprint if left_embedder else None) != (
            right_embedder.fingerprint if right_embedder else None):
        raise ValueError("embedder fingerprint differs")
    if left.plan.source_cut != right.plan.source_cut:
        raise ValueError("source_cut differs")
    if left.plan.revocation_authority != right.plan.revocation_authority:
        raise ValueError("revocation_authority differs")


def _measurement(arm: _Arm, key: CaseKey, group: str) -> dict[str, object] | None:
    row = arm.cases.get(key)
    if row is None or row.group != group:
        return None
    return {"pass@k": row.pass_at_k, "pass^k": row.pass_hat_k, "trials": arm.trials.get(key, {})}


def _differs(left: bool | None, right: bool | None) -> bool:
    return left is not None and right is not None and left != right


def _report(left: _Arm, right: _Arm) -> dict[str, object]:
    groups: dict[str, list[dict[str, object]]] = {"anchored": [], "counterfactual": []}
    disagreements = []
    left_bind = {row.corpus: row.bind for row in left.receipt.corpora}
    right_bind = {row.corpus: row.bind for row in right.receipt.corpora}
    # ponytail: the comparability rule binds k and permits different statistics.
    bind_differences = {name: {"left": bind, "right": right_bind[name]}
                        for name, bind in left_bind.items() if bind != right_bind[name]}
    for key in sorted(left.planned_cases):
        corpus, case = key
        left_row, right_row = left.cases.get(key), right.cases.get(key)
        identity = {"corpus": corpus, "id": case}
        if left_row is not None and right_row is not None and (
            _differs(left_row.pass_at_k, right_row.pass_at_k)
            or _differs(left_row.pass_hat_k, right_row.pass_hat_k)
        ):
            disagreements.append(identity)
        recorded_groups = {row.group for row in (left_row, right_row) if row is not None}
        for group in recorded_groups or {"unmeasured"}:
            groups.setdefault(group, []).append({
                **identity, "left": _measurement(left, key, group),
                "right": _measurement(right, key, group),
            })
    return {
        "subject_shas": {"left": left.plan.subject_sha, "right": right.plan.subject_sha},
        **groups, "disagreements": disagreements, "bind_differences": bind_differences,
    }


def compare_main(argv: Sequence[str]) -> int:
    """Verify and compare one or two run directories."""
    parser = argparse.ArgumentParser(prog="python -m evals compare")
    parser.add_argument("left", type=Path, metavar="RUN_DIR")
    parser.add_argument("right", type=Path, nargs="?", metavar="RUN_DIR")
    args = parser.parse_args(argv)
    arms = []
    for label, directory in (("left", args.left), ("right", args.right)):
        if directory is None:
            continue
        try:
            arms.append(_load_arm(directory))
        except ValueError as exc:
            print(f"refusing to compare {label} arm ({directory}): {exc}", file=sys.stderr)
            return 2
    if len(arms) == 1:
        print("single_arm_no_improvement")
        return 0
    left, right = arms
    try:
        _check_comparability(left, right)
    except ValueError as exc:
        print(f"refusing to compare: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(_report(left, right), indent=2, sort_keys=True))
    return 0
