import json
import os
import stat

import pytest

from evals.approvals import ApprovalError, append_approval, read_approvals, require_approval

DIGEST = "a" * 64


def path(tmp_path):
    root = tmp_path / "state" / "nora" / "evals"
    root.mkdir(parents=True)
    os.chmod(tmp_path / "state", 0o700)
    os.chmod(tmp_path / "state" / "nora", 0o700)
    os.chmod(root, 0o700)
    return root / "approvals.jsonl"


def test_append_is_private_append_only_and_actor_is_host_identity(tmp_path):
    p = path(tmp_path)
    first = append_approval("plan", DIGEST, path=p)
    second = append_approval("lock", "b" * 64, path=p)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    rows = read_approvals(p)
    assert rows == [first, second]
    assert rows[0]["actor"] == rows[1]["actor"] and rows[0]["actor"]
    assert rows[0]["kind"] == "plan" and rows[1]["kind"] == "lock"
    require_approval("plan", DIGEST, path=p)


def test_require_approval_matches_kind_and_hash_exactly(tmp_path):
    p = path(tmp_path)
    append_approval("plan", DIGEST, path=p)
    with pytest.raises(ApprovalError):
        require_approval("lock", DIGEST, path=p)
    with pytest.raises(ApprovalError):
        require_approval("plan", "b" * 64, path=p)
    with pytest.raises(ApprovalError):
        append_approval("not-a-kind", DIGEST, path=p)


def test_symlink_over_permissive_and_malformed_files_are_refused(tmp_path):
    p = path(tmp_path)
    target = tmp_path / "target"
    target.write_text("")
    p.symlink_to(target)
    with pytest.raises(ApprovalError):
        read_approvals(p)
    p.unlink()
    p.write_text(json.dumps({"kind": "plan", "hash": DIGEST}) + "\n")
    os.chmod(p, 0o644)
    with pytest.raises(ApprovalError):
        read_approvals(p)
    os.chmod(p, 0o600)
    p.write_text("not json\n")
    with pytest.raises(ApprovalError):
        read_approvals(p)


def test_actor_is_never_an_argument(tmp_path):
    p = path(tmp_path)
    entry = append_approval("calibration-set", DIGEST, path=p)
    assert entry["actor"] != "argument-supplied-operator"
    assert set(entry) == {"kind", "hash", "at", "actor"}
