"""The committed judge lock and its fail-closed preflight."""

from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.approvals import ApprovalError, require_approval
from evals.judge import SYSTEM_PROMPT, parse_judge_answer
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
) -> str:
    """Version the judgement: prompt, schema, rubric and parser all change it."""
    if rubric_bytes is None:
        rubric_bytes = (EVALS_ROOT / "rebuilt" / "rubric.py").read_bytes()
    if parser_source is None:
        parser_source = inspect.getsource(parse_judge_answer)
    payload = {
        "system_prompt_sha256": _sha(system_prompt.encode()),
        "projection_schema_version": projection_schema_version,
        "rubric_sha256": _sha(rubric_bytes),
        "parser_sha256": _sha(parser_source.encode()),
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
    receipt = _load_receipt(receipt_path(evidence_root, lock.receipt_id))
    embedded_id = receipt.get("receipt_id")
    if (not isinstance(embedded_id, str) or len(embedded_id) != 64
            or any(c not in "0123456789abcdef" for c in embedded_id)
            or receipt_content_id(receipt) != embedded_id):
        raise LockError("calibration receipt content does not match its id")
    if (receipt.get("judge_version") != lock.judge_version
            or receipt.get("calibration_set_digest") != lock.calibration_set_digest
            or receipt.get("served_model") != lock.served_model):
        raise LockError("calibration receipt does not match the lock")
    if embedded_id != lock.receipt_id:
        raise LockError("calibration receipt id does not match the approved lock")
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
