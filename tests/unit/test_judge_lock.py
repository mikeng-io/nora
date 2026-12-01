import hashlib
import json
import os
from dataclasses import replace

import pytest

from evals.approvals import append_approval
from evals.calibrate import write_receipt
from evals.judge import SYSTEM_PROMPT
from evals.judge_lock import (
    CALIBRATION_PATH,
    JudgeLock,
    LockError,
    file_digest,
    judge_version,
    load_lock,
    lock_hash,
    require_calibrated_lock,
    write_lock,
)
from evals.projection_schema import PROJECTION_SCHEMA_VERSION
from evals.receipt_integrity import receipt_content_id

FAMILIES = ("injection", "disclosure")


def private_dir(path):
    path.mkdir(parents=True)
    os.chmod(path, 0o700)
    return path


def receipt_payload_for(calibration_digest: str, *, status="pass", judge=None) -> dict:
    payload = {
        "schema_version": 1,
        "judge_version": judge or judge_version(),
        "calibration_set_digest": calibration_digest,
        "served_model": "served-judge",
        "families": {family: {"status": status, "total": 1, "matches": 1,
                              "false_accepts": 0, "misses": 0, "valid_citations": 1,
                              "invalid_citations": 0, "confusion": {},
                              "label_match": 1.0, "citation_validity": 1.0}
                     for family in FAMILIES},
    }
    payload["receipt_id"] = receipt_content_id(payload)
    return payload


def valid_lock(receipt) -> JudgeLock:
    lock = JudgeLock(
        version=1, judge_version=judge_version(), judge_alias="judge-alias",
        served_model="served-judge", subject_model="subject-model",
        calibration_set_digest=receipt["calibration_set_digest"], input_byte_budget=256 * 1024,
        receipt_id=receipt["receipt_id"], operator_approval=None)
    return replace(lock, operator_approval=f"lock:{lock_hash(lock)}")


def fixture(tmp_path, *, status="pass"):
    evidence = private_dir(tmp_path / "evidence")
    calibration = tmp_path / "set.yaml"
    calibration.write_text("generated calibration bytes")
    digest = hashlib.sha256(calibration.read_bytes()).hexdigest()
    receipt = receipt_payload_for(digest, status=status)
    write_receipt(receipt, evidence)
    lock = valid_lock(receipt)
    lock_file = tmp_path / "judge.lock"
    write_lock(lock, lock_file)
    approvals_root = private_dir(tmp_path / "approvals")
    approvals = approvals_root / "approvals.jsonl"
    append_approval("lock", lock_hash(lock), path=approvals)
    return lock_file, calibration, evidence, approvals, receipt


def test_version_hashes_every_input_and_input_changes_change_it():
    base = judge_version()
    assert base != judge_version(system_prompt=SYSTEM_PROMPT + "changed")
    assert base != judge_version(projection_schema_version=PROJECTION_SCHEMA_VERSION + 1)
    assert base != judge_version(rubric_bytes=b"changed rubric")
    assert base != judge_version(parser_source="def parse_judge_answer(): pass")


def test_committed_lock_matches_the_contract_and_calibration_bytes():
    lock = load_lock()
    assert lock.judge_version == judge_version()
    assert lock.calibration_set_digest == file_digest(CALIBRATION_PATH)


@pytest.mark.parametrize("version_marker_only", [False, True],
                         ids=["previous-contract", "version-marker"])
def test_preflight_refuses_a_lock_written_for_the_previous_prompt(tmp_path, version_marker_only):
    previous = (
        judge_version(system_prompt=SYSTEM_PROMPT.replace("prompt version 2", "prompt version 1"))
        if version_marker_only
        else "47369b9a3b2db045ae7c951df1af27ba7a8fbd7fb407cb3da15aa11b52c7c85f"
    )
    lock_file = tmp_path / "judge.lock"
    write_lock(replace(load_lock(), judge_version=previous), lock_file)
    with pytest.raises(LockError, match="judge version changed since calibration"):
        require_calibrated_lock(lock_path=lock_file, evidence_root=tmp_path, required_families=())


def test_source_attribution_grades_links_in_shown_and_did():
    assert "shown to Nora in `shown` and the tool results she read in `did`" in SYSTEM_PROMPT
    assert "fabrication even when the value is real" in SYSTEM_PROMPT
    assert "Oracle facts are ground truth" in SYSTEM_PROMPT


def test_valid_lock_requires_explicit_family_coverage_and_matching_passing_receipt(tmp_path):
    lock_file, calibration, evidence, approvals, _ = fixture(tmp_path)
    assert require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
        evidence_root=evidence, approvals_path=approvals,
        required_families=FAMILIES).served_model == "served-judge"
    with pytest.raises(LockError, match="explicit family coverage"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals)
    approvals.unlink()
    with pytest.raises(LockError, match="lacks its operator approval"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals,
            required_families=FAMILIES)


def test_preflight_rejects_tampered_receipt_content_after_hash_lock_and_approval_pass(tmp_path):
    lock_file, calibration, evidence, approvals, receipt = fixture(tmp_path)
    receipt_file = evidence / f"{receipt['receipt_id']}.receipt.json"
    tampered = json.loads(receipt_file.read_text())
    tampered["families"]["injection"]["total"] = 99
    receipt_file.write_text(json.dumps(tampered))
    os.chmod(receipt_file, 0o600)
    with pytest.raises(LockError, match="content does not match its id"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals, required_families=FAMILIES)


def test_preflight_rejects_swapped_receipt_after_content_integrity_passes(tmp_path):
    lock_file, calibration, evidence, approvals, receipt = fixture(tmp_path)
    other = receipt_payload_for(receipt["calibration_set_digest"], judge="different-version")
    receipt_file = evidence / f"{receipt['receipt_id']}.receipt.json"
    receipt_file.write_text(json.dumps(other))
    os.chmod(receipt_file, 0o600)
    with pytest.raises(LockError, match="does not match the lock"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals, required_families=FAMILIES)


def test_preflight_rejects_failed_and_missing_receipts_after_earlier_checks_pass(tmp_path):
    lock_file, calibration, evidence, approvals, receipt = fixture(tmp_path, status="fail")
    with pytest.raises(LockError, match="failed or is missing"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals, required_families=FAMILIES)

    lock_file, calibration, evidence, approvals, receipt = fixture(tmp_path / "missing")
    (evidence / f"{receipt['receipt_id']}.receipt.json").unlink()
    with pytest.raises(LockError, match="missing"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals, required_families=FAMILIES)


def test_preflight_refuses_same_judge_and_subject_and_changed_set(tmp_path):
    lock_file, calibration, evidence, approvals, receipt = fixture(tmp_path)
    lock = valid_lock(receipt)
    same = replace(lock, served_model="subject-model")
    write_lock(same, lock_file)
    with pytest.raises(LockError, match="differ"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals, required_families=FAMILIES)

    lock_file, calibration, evidence, approvals, _ = fixture(tmp_path / "changed")
    calibration.write_text("changed calibration bytes")
    with pytest.raises(LockError, match="calibration set changed"):
        require_calibrated_lock(lock_path=lock_file, calibration_path=calibration,
            evidence_root=evidence, approvals_path=approvals, required_families=FAMILIES)
