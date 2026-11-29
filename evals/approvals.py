"""Private operator approvals for plans, locks and calibration sets."""

from __future__ import annotations

import json
import os
import pwd
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

KINDS = {"plan", "lock", "calibration-set"}


class ApprovalError(RuntimeError):
    pass


def trusted_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    root = Path(state) if state else Path.home() / ".local" / "state"
    return root / "nora" / "evals" / "approvals.jsonl"


def _check(path: Path, *, for_write: bool) -> None:
    parent = path.parent
    try:
        info = parent.stat()
    except OSError as exc:
        raise ApprovalError("approvals directory unavailable") from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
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


def append_approval(kind: str, digest: str, *, path: Path | None = None) -> dict[str, Any]:
    """Append one approval; the actor is the host identity, never an argument."""
    _valid(kind, digest)
    path = path or trusted_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    _check(path, for_write=True)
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


def read_approvals(path: Path) -> list[dict[str, Any]]:
    _check(path, for_write=False)
    if not path.exists():
        return []
    try:
        rows = []
        for line in path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("approval row is not an object")
                rows.append(row)
        return rows
    except (OSError, ValueError) as exc:
        raise ApprovalError("approvals file is malformed or unreadable") from exc


def require_approval(kind: str, digest: str, *, path: Path | None = None) -> None:
    _valid(kind, digest)
    path = path or trusted_path()
    for row in read_approvals(path):
        if row.get("kind") == kind and row.get("hash") == digest:
            return
    raise ApprovalError(f"missing operator approval for {kind}")
