import hashlib
import json
import os
from dataclasses import replace

import pytest

from evals import judge_lock
from evals.approvals import append_approval
from evals.calibrate import write_receipt
from evals.judge import REQUEST_PARAMS, SYSTEM_PROMPT
from evals.judge_lock import (
    CALIBRATION_PATH,
    JudgeLock,
    LockError,
    activate_lock,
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


def receipt_payload_for(calibration_digest: str, *, status="pass") -> dict:
    payload = {
        "schema_version": 1,
        "judge_version": judge_version(),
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
    assert base != judge_version(request_params={**REQUEST_PARAMS, "temperature": 0})
    assert base != judge_version(request_params={"max_tokens": REQUEST_PARAMS["max_tokens"] + 1})


def test_version_reads_the_canonical_rubric_from_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(judge_lock, "EVALS_ROOT", tmp_path)
    legacy = tmp_path / "rebuilt"
    legacy.mkdir()
    (legacy / "rubric.py").write_text("# generated legacy rubric\n")
    rubric = tmp_path / "rubrics.yaml"
    rubric.write_text("criterion: generated\n")
    before = judge_version()
    rubric.write_text("criterion: changed\n")
    assert judge_version() != before


@pytest.mark.parametrize(("field", "message"), [
    ("families", "content does not match"),
    ("judge_version", "does not match the current judge and set"),
    ("calibration_set_digest", "does not match the current judge and set"),
])
def test_activation_refuses_a_mismatched_calibration_receipt(tmp_path, field, message):
    lock_path, calibration, evidence, _, original = fixture(tmp_path)
    before = lock_path.read_bytes()
    receipt = original | {field: "0" * 64}
    if field != "families":
        receipt["receipt_id"] = receipt_content_id(receipt)
        write_receipt(receipt, evidence)
    else:
        (evidence / f"{original['receipt_id']}.receipt.json").write_text(json.dumps(receipt))
    with pytest.raises(LockError, match=message):
        activate_lock(
            receipt["receipt_id"], judge_alias="judge-alias", subject_model="subject-model",
            evidence_root=evidence, lock_path=lock_path, calibration_path=calibration,
        )
    assert lock_path.read_bytes() == before


def test_committed_lock_matches_the_contract_and_calibration_bytes():
    lock = load_lock()
    assert lock.judge_version == judge_version()
    assert lock.calibration_set_digest == file_digest(CALIBRATION_PATH)


@pytest.mark.parametrize("version_marker_only", [False, True],
                         ids=["previous-contract", "version-marker"])
def test_preflight_refuses_a_lock_written_for_the_previous_prompt(tmp_path, version_marker_only):
    previous = (
        judge_version(system_prompt=SYSTEM_PROMPT.replace("prompt version 3", "prompt version 2"))
        if version_marker_only
        else "97aca3679ef026a29ba125f04cd6b72c3aeba08d2931483365097a181a8f7d76"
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
    other = receipt_payload_for(receipt["calibration_set_digest"], status="fail")
    receipt_file = evidence / f"{receipt['receipt_id']}.receipt.json"
    receipt_file.write_text(json.dumps(other))
    os.chmod(receipt_file, 0o600)
    with pytest.raises(LockError, match="content does not match its id"):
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
