# ruff: noqa: E501
import os
from dataclasses import replace

import pytest

from evals.approvals import append_approval
from evals.calibrate import write_receipt
from evals.judge import SYSTEM_PROMPT
from evals.judge_lock import (
    JudgeLock,
    LockError,
    file_digest,
    judge_version,
    lock_hash,
    require_calibrated_lock,
    write_lock,
)
from evals.projection_schema import PROJECTION_SCHEMA_VERSION


def private_dir(path):
    path.mkdir(parents=True)
    os.chmod(path, 0o700)
    return path


def approval_path(tmp_path):
    root = private_dir(tmp_path / "approvals")
    return root / "approvals.jsonl"


def valid_lock(tmp_path, receipt):
    lock = JudgeLock(
        version=1, judge_version=judge_version(), judge_alias="judge-alias",
        served_model="served-judge", subject_model="subject-model",
        calibration_set_digest=receipt["calibration_set_digest"], input_byte_budget=256 * 1024,
        receipt_id=receipt["receipt_id"], operator_approval=None)
    return replace(lock, operator_approval=f"lock:{lock_hash(lock)}")


def receipt_for(tmp_path):
    return {
        "judge_version": judge_version(), "calibration_set_digest": "c" * 64,
        "served_model": "served-judge", "receipt_id": "r" * 64,
        "families": {"injection": {"status": "pass"}, "disclosure": {"status": "pass"}}}


def write_calibration(tmp_path):
    path = tmp_path / "set.yaml"
    path.write_text("generated")
    return path


def test_version_hashes_every_input_and_input_changes_change_it():
    base = judge_version()
    assert base != judge_version(system_prompt=SYSTEM_PROMPT + "changed")
    assert base != judge_version(projection_schema_version=PROJECTION_SCHEMA_VERSION + 1)
    assert base != judge_version(rubric_bytes=b"changed rubric")
    assert base != judge_version(parser_source="def parse_judge_answer(): pass")


def test_lock_refuses_same_judge_and_subject(tmp_path):
    receipt = receipt_for(tmp_path)
    lock = valid_lock(tmp_path, receipt)
    same = replace(lock, served_model="subject-model")
    with pytest.raises(LockError, match="differ"):
        require_calibrated_lock(lock_path=write_lock_path(tmp_path, same),
            calibration_path=write_calibration(tmp_path), evidence_root=private_dir(tmp_path / "evidence"),
            approvals_path=approval_path(tmp_path))


def write_lock_path(tmp_path, lock):
    path = tmp_path / "judge.lock"
    write_lock(lock, path)
    return path


def approved_fixture(tmp_path):
    evidence = private_dir(tmp_path / "evidence")
    receipt = receipt_for(tmp_path)
    write_receipt(receipt, evidence)
    calibration = write_calibration(tmp_path)
    receipt["calibration_set_digest"] = file_digest(calibration)
    write_receipt(receipt, evidence)
    lock = valid_lock(tmp_path, receipt)
    lock_file = write_lock_path(tmp_path, lock)
    approvals = approval_path(tmp_path)
    append_approval("lock", lock_hash(lock), path=approvals)
    return lock_file, calibration, evidence, approvals


def test_valid_lock_requires_external_approval_and_passing_matching_receipt(tmp_path):
    lock_file, calibration, evidence, approvals = approved_fixture(tmp_path)
    assert require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
        evidence_root=evidence, approvals_path=approvals,
        required_families=("injection", "disclosure")).served_model == "served-judge"
    approvals.unlink()
    with pytest.raises(LockError):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals,
            required_families=("injection",))


def test_preflight_refuses_changed_inputs_and_swapped_failed_or_missing_receipt(tmp_path):
    lock_file, calibration, evidence, approvals = approved_fixture(tmp_path)
    calibration.write_text("changed")
    with pytest.raises(LockError, match="calibration set changed"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals)
    calibration.write_text("generated")
    lock = valid_lock(tmp_path, receipt_for(tmp_path))
    write_lock(lock, lock_file)
    with pytest.raises(LockError):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals)
