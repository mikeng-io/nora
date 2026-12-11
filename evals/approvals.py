"""Private operator approvals for plans, locks, calibration sets and reflection keys.

Ceiling: these rows prove only that this host account appended them; they cannot
distinguish the operator from a same-account agent.
"""

from __future__ import annotations

import json
import os
import pwd
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

KINDS = {"plan", "lock", "calibration-set", "reflection-key"}


class ApprovalError(RuntimeError):
    pass


def trusted_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    root = Path(state) if state else Path.home() / ".local" / "state"
    return root / "nora" / "evals" / "approvals.jsonl"


def _checkout_local(path: Path) -> bool:
    resolved = path.resolve()
    for directory in resolved.parents:
        try:
            # A checkout has a .git directory or a gitfile (linked worktree/submodule).
            (directory / ".git").lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ApprovalError("cannot verify approval state is outside a checkout") from exc
        return True
    return False


def _check(path: Path) -> None:
    parent = path.parent
    if _checkout_local(path):
        raise ApprovalError("approval state inside a checkout is refused")
    try:
        info = parent.lstat()
    except OSError as exc:
        raise ApprovalError("approvals directory unavailable") from exc
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_mode & 0o077 or info.st_uid != os.getuid()):
        raise ApprovalError("approvals directory is not owner-only")
    try:
        file_info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ApprovalError("approvals file unreadable") from exc
    if (not stat.S_ISREG(file_info.st_mode) or stat.S_ISLNK(file_info.st_mode)
            or file_info.st_uid != os.getuid() or stat.S_IMODE(file_info.st_mode) != 0o600):
        raise ApprovalError("approvals file is not a private regular file")


def _valid(kind: str, digest: str) -> None:
    if kind not in KINDS:
        raise ApprovalError("unknown approval kind")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ApprovalError("approval hash is a lowercase sha256 hex digest")


def _prepare_write_path(path: Path) -> None:
    """Validate before modification; never chmod a directory that already existed."""
    parent = path.parent
    if _checkout_local(path):
        raise ApprovalError("approval state inside a checkout is refused")
    if parent.exists() or parent.is_symlink():
        _check(path)
        return
    parent.mkdir(mode=0o700, parents=True)
    _check(path)


def append_approval(kind: str, digest: str, *, path: Path | None = None) -> dict[str, Any]:
    """Append one approval; the actor is the host identity, never an argument."""
    _valid(kind, digest)
    path = (path or trusted_path()).expanduser()
    _prepare_write_path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        entry = {
            "kind": kind,
            "hash": digest,
            "at": datetime.now(UTC).isoformat(),
            "actor": pwd.getpwuid(os.getuid()).pw_name,
        }
        os.write(fd, (json.dumps(entry, sort_keys=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    return entry


def _validate_row(row: Any) -> dict[str, Any]:
    if not isinstance(row, dict) or set(row) != {"kind", "hash", "at", "actor"}:
        raise ValueError("approval row is not a complete typed record")
    kind, digest, at, actor = row["kind"], row["hash"], row["at"], row["actor"]
    if not all(isinstance(value, str) for value in (kind, digest, at, actor)):
        raise ValueError("approval row fields are strings")
    _valid(kind, digest)
    if not actor or actor != pwd.getpwuid(os.getuid()).pw_name:
        raise ValueError("approval actor is not the host identity")
    try:
        stamp = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("approval timestamp is not ISO-8601") from exc
    if stamp.tzinfo is None or stamp.tzinfo.utcoffset(stamp) is None:
        raise ValueError("approval timestamp requires a timezone")
    return row


def read_approvals(path: Path) -> list[dict[str, Any]]:
    path = path.expanduser()
    _check(path)
    if not path.exists():
        return []
    try:
        rows = []
        for line in path.read_text().splitlines():
            if line.strip():
                rows.append(_validate_row(json.loads(line)))
        return rows
    except (OSError, ValueError, ApprovalError) as exc:
        raise ApprovalError("approvals file is malformed or unreadable") from exc


def require_approval(kind: str, digest: str, *, path: Path | None = None) -> None:
    _valid(kind, digest)
    path = path or trusted_path()
    for row in read_approvals(path):
        if row["kind"] == kind and row["hash"] == digest:
            return
    raise ApprovalError(f"missing operator approval for {kind}")
