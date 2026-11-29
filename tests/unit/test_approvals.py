import json
import os
import stat
import subprocess
import uuid
from pathlib import Path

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
    append_approval("plan", DIGEST, path=p)
    valid = p.read_text()
    p.unlink()
    target = tmp_path / "target"
    target.write_text("")
    p.symlink_to(target)
    with pytest.raises(ApprovalError):
        read_approvals(p)
    p.unlink()
    old_umask = os.umask(0o027)
    try:
        p.write_text(valid)
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(p.stat().st_mode) == 0o640
    with pytest.raises(ApprovalError, match="not a private regular file"):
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



def test_incomplete_or_invalid_records_grant_nothing(tmp_path):
    p = path(tmp_path)
    rows = [
        {"kind": "plan", "hash": DIGEST},
        {"kind": "plan", "hash": DIGEST, "at": "not-a-time", "actor": "nobody"},
        {"kind": "plan", "hash": DIGEST, "at": "2026-01-01T00:00:00+00:00", "actor": "forged"},
    ]
    for row in rows:
        p.write_text(json.dumps(row) + "\n")
        os.chmod(p, 0o600)
        with pytest.raises(ApprovalError):
            read_approvals(p)
        with pytest.raises(ApprovalError):
            require_approval("plan", DIGEST, path=p)


def test_checkout_local_state_is_refused_before_any_directory_is_created():
    inside = Path.cwd() / f"generated-approval-state-{uuid.uuid4().hex}" / "approvals.jsonl"
    try:
        with pytest.raises(ApprovalError):
            append_approval("plan", DIGEST, path=inside)
    finally:
        if inside.exists():
            inside.unlink()
        if inside.parent.exists():
            inside.parent.rmdir()
    assert not inside.parent.exists()


def test_separate_checkout_state_is_refused_before_any_directory_is_created(tmp_path):
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "--quiet", str(checkout)], check=True)  # noqa: S603
    resolved = checkout / "nested"
    resolved.mkdir()
    alias = tmp_path / "external-alias"
    alias.symlink_to(resolved, target_is_directory=True)
    destination = alias / "state" / "approvals.jsonl"
    with pytest.raises(ApprovalError, match="inside a checkout"):
        append_approval("plan", DIGEST, path=destination)
    assert not (resolved / "state").exists()


def test_symlinked_state_directory_is_refused_before_the_file_is_modified(tmp_path):
    target = tmp_path / "target-state"
    target.mkdir()
    os.chmod(target, 0o700)
    linked = tmp_path / "linked-state"
    linked.symlink_to(target, target_is_directory=True)
    p = linked / "approvals.jsonl"
    with pytest.raises(ApprovalError):
        append_approval("plan", DIGEST, path=p)
    assert not (target / "approvals.jsonl").exists()


def test_existing_over_permissive_parent_is_refused_not_chmodded(tmp_path):
    root = tmp_path / "loose"
    old_umask = os.umask(0o027)
    try:
        root.mkdir()
    finally:
        os.umask(old_umask)
    p = root / "approvals.jsonl"
    with pytest.raises(ApprovalError, match="not owner-only"):
        append_approval("plan", DIGEST, path=p)
    assert stat.S_IMODE(root.stat().st_mode) == 0o750
    assert not p.exists()
