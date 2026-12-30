"""Shared constants, errors, and pure path/limit helpers for `computerd`."""

from __future__ import annotations

import fnmatch
import os
import re
from typing import IO, Any

SCOPE_RE = re.compile(r"^[0-9a-f]{16,64}$")

# Shared by computerd (LOCK_SH) and `nora-computer restore` (LOCK_EX).
RESTORE_LOCK = ".restore.lock"

MAX_OUTPUT_CHARS = 100_000
MAX_READ_CHARS = 200_000
MAX_READ_FILE_BYTES = 8 * 1024 * 1024
MAX_TRANSFER_BYTES = 50 * 1024 * 1024
MAX_LIST_ENTRIES = 1000
MAX_RUN_SECONDS = 900
MATCH_ALL = frozenset({"", "*", "**", "**/*"})

MAX_STATE_FILES = 50
MAX_STATE_WALK = 20_000
TMUX_SERVER_COMM = "tmux: server"
MAX_STATE_PROCESSES = 20
PROCESS_COMMAND_CHARS = 80
STATE_SKIP_DIRS = frozenset({"node_modules", "__pycache__"})
TMUX_SECONDS = 10.0
TMUX_SESSIONS_FORMAT = "#{session_name}\t#{session_created}\t#{session_attached}"
TMUX_PANES_FORMAT = "#{session_name}\t#{pane_dead}\t#{pane_current_command}\t#{pane_pid}"
IDLE_COMMANDS = frozenset({"bash", "sh", "dash", "zsh", "fish", "login"})
TMUX_NO_SERVER = (
    "no server running",
    "error connecting",
    "no such file or directory",
    "connection refused",
)

TOKEN_ENV = "COMPUTERD_TOKEN"  # noqa: S105 - the variable NAME, not a secret
SCOPE_ENV = "COMPUTERD_SCOPE"

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW


class RefusedError(Exception):
    """A request refused as asked; becomes `denied`."""


class MissingError(Exception):
    """The thing asked about is not there; becomes `nothing_found`."""


def _components(raw: Any) -> list[str]:
    """Split a relative path into components, refusing escapes and NULs."""
    if not isinstance(raw, str) or raw.startswith("/") or "\x00" in raw:
        raise RefusedError("path must be relative to the workspace")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise RefusedError("path escapes the workspace")
    return parts


def _bounded(f: IO[bytes], limit: int) -> tuple[str, bool]:
    """Return the first 3/4 and last 1/4 of `limit` bytes from `f`."""
    size = f.seek(0, os.SEEK_END)
    head_n = limit * 3 // 4
    tail_n = limit - head_n
    f.seek(0)
    if size <= limit:
        return f.read().decode("utf-8", errors="replace"), False
    head = f.read(head_n).decode("utf-8", errors="replace")
    f.seek(size - tail_n)
    tail = f.read(tail_n).decode("utf-8", errors="replace")
    return f"{head}\n…[{size - head_n - tail_n} bytes omitted]…\n{tail}", True


def _matches(rel: str, name: str, pattern: str) -> bool:
    if pattern in MATCH_ALL:
        return True
    if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatch(rel, pattern[3:])


def _int(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _float(raw: Any, default: float) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _limit(raw: Any, ceiling: int, *, default: int | None = None) -> int:
    """Clamp a caller cap into `[1, ceiling]`, using `default` or `ceiling` when non-positive."""
    value = _int(raw, 0)
    if value <= 0:
        value = default if default is not None else ceiling
    return min(value, ceiling)
