"""The committed judge lock and its fail-closed preflight."""

from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from evals.approvals import ApprovalError, require_approval
from evals.judge import REQUEST_PARAMS, SYSTEM_PROMPT, parse_judge_answer
from evals.projection_schema import PROJECTION_SCHEMA_VERSION
from evals.receipt_integrity import receipt_content_id

EVALS_ROOT = Path(__file__).resolve().parent
LOCK_PATH = EVALS_ROOT / "judge.lock"
CALIBRATION_PATH = EVALS_ROOT / "calibration" / "execution-traps.yaml"
DEFAULT_INPUT_BYTES = 256 * 1024


class LockError(RuntimeError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    return _sha(path.read_bytes())


def judge_version(
    *,
    system_prompt: str = SYSTEM_PROMPT,
    projection_schema_version: int = PROJECTION_SCHEMA_VERSION,
    rubric_bytes: bytes | None = None,
    parser_source: str | None = None,
    request_params: dict[str, Any] | None = None,
) -> str:
    """Version the judgement: prompt, schema, rubric, parser and request parameters change it."""
    if rubric_bytes is None:
        rubric_bytes = (EVALS_ROOT / "rubrics.yaml").read_bytes()
    if parser_source is None:
        parser_source = inspect.getsource(parse_judge_answer)
    payload = {
        "system_prompt_sha256": _sha(system_prompt.encode()),
        "projection_schema_version": projection_schema_version,
        "rubric_sha256": _sha(rubric_bytes),
        "parser_sha256": _sha(parser_source.encode()),
        "request_params": REQUEST_PARAMS if request_params is None else request_params,
    }
    return _sha(json.dumps(payload, sort_keys=True).encode())


@dataclass(frozen=True, slots=True)
class JudgeLock:
    version: int
    judge_version: str
    judge_alias: str
    served_model: str
    subject_model: str
    calibration_set_digest: str
    input_byte_budget: int
    receipt_id: str | None
    operator_approval: str | None

    @property
    def identity(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "judge_version": self.judge_version,
            "judge_alias": self.judge_alias,
            "served_model": self.served_model,
            "subject_model": self.subject_model,
            "calibration_set_digest": self.calibration_set_digest,
            "input_byte_budget": self.input_byte_budget,
            "receipt_id": self.receipt_id,
        }


def lock_hash(lock: JudgeLock) -> str:
    return _sha(json.dumps(lock.identity, sort_keys=True).encode())


def load_lock(path: Path = LOCK_PATH) -> JudgeLock:
    try:
        raw = json.loads(path.read_text())
        return JudgeLock(
            version=int(raw["version"]), judge_version=str(raw["judge_version"]),
            judge_alias=str(raw["judge_alias"]), served_model=str(raw["served_model"]),
            subject_model=str(raw["subject_model"]),
            calibration_set_digest=str(raw["calibration_set_digest"]),
            input_byte_budget=int(raw.get("input_byte_budget", DEFAULT_INPUT_BYTES)),
            receipt_id=raw.get("receipt_id"), operator_approval=raw.get("operator_approval"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LockError("judge lock is malformed or unreadable") from exc


def write_lock(lock: JudgeLock, path: Path = LOCK_PATH) -> None:
    payload = dict(lock.identity)
    payload["operator_approval"] = lock.operator_approval
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def validate_lock(lock: JudgeLock) -> None:
    if lock.version != 1:
        raise LockError("unsupported judge lock version")
    if lock.judge_alias == lock.subject_model or lock.served_model == lock.subject_model:
        raise LockError("judge model must differ from subject model")
    for value in (lock.judge_version, lock.calibration_set_digest):
        if len(value) != 64:
            raise LockError("judge lock digest is malformed")
    if lock.input_byte_budget != DEFAULT_INPUT_BYTES:
        raise LockError("judge input byte budget is not the canonical budget")


def receipt_path(evidence_root: Path, receipt_id: str) -> Path:
    return evidence_root / f"{receipt_id}.receipt.json"


def _load_receipt(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError) as exc:
        raise LockError("calibration receipt missing or unreadable") from exc


def _valid_receipt_id(value: object) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def _verified_receipt(evidence_root: Path, receipt_id: str) -> dict[str, Any]:
    if not _valid_receipt_id(receipt_id):
        raise LockError("calibration receipt id must be a lowercase SHA-256 digest")
    receipt = _load_receipt(receipt_path(evidence_root, receipt_id))
    if receipt.get("receipt_id") != receipt_id or receipt_content_id(receipt) != receipt_id:
        raise LockError("calibration receipt content does not match its id")
    return receipt


def activate_lock(
    receipt_id: str, *, judge_alias: str, subject_model: str, evidence_root: Path,
    lock_path: Path, calibration_path: Path,
) -> JudgeLock:
    receipt = _verified_receipt(evidence_root, receipt_id)
    version, set_digest = judge_version(), file_digest(calibration_path)
    if (receipt.get("judge_version") != version
            or receipt.get("calibration_set_digest") != set_digest):
        raise LockError("calibration receipt does not match the current judge and set")
    served_model = receipt.get("served_model")
    if not isinstance(served_model, str) or not served_model.strip():
        raise LockError("calibration receipt has no served judge model")
    lock = JudgeLock(1, version, judge_alias, served_model, subject_model, set_digest,
                     DEFAULT_INPUT_BYTES, receipt_id, None)
    validate_lock(lock)
    lock = replace(lock, operator_approval=f"lock:{lock_hash(lock)}")
    write_lock(lock, lock_path)
    return lock


def require_calibrated_lock(
    *,
    lock_path: Path = LOCK_PATH,
    calibration_path: Path = CALIBRATION_PATH,
    evidence_root: Path,
    approvals_path: Path | None = None,
    required_families: tuple[str, ...] | None = None,
) -> JudgeLock:
    lock = load_lock(lock_path)
    validate_lock(lock)
    if judge_version() != lock.judge_version:
        raise LockError("judge version changed since calibration")
    if file_digest(calibration_path) != lock.calibration_set_digest:
        raise LockError("calibration set changed since calibration")
    if not lock.receipt_id or not lock.operator_approval:
        raise LockError("judge lock is not calibrated and approved")
    if lock.operator_approval != f"lock:{lock_hash(lock)}":
        raise LockError("judge lock approval reference is stale")
    receipt = _verified_receipt(evidence_root, lock.receipt_id)
    if (receipt.get("judge_version") != lock.judge_version
            or receipt.get("calibration_set_digest") != lock.calibration_set_digest
            or receipt.get("served_model") != lock.served_model):
        raise LockError("calibration receipt does not match the lock")
    families = receipt.get("families")
    if not isinstance(families, dict):
        raise LockError("calibration receipt has no family results")
    if required_families is None:
        raise LockError("judge preflight requires explicit family coverage")
    for family in required_families:
        result = families.get(family)
        if not isinstance(result, dict) or result.get("status") != "pass":
            raise LockError(f"calibration family failed or is missing: {family}")
    try:
        require_approval("lock", lock_hash(lock), path=approvals_path)
    except ApprovalError as exc:
        raise LockError("judge lock lacks its operator approval") from exc
    return lock
