"""No-follow `/proc` and file-digest helpers for `computerd`."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any

from computer_common import (
    _READ_FLAGS,
    IDLE_COMMANDS,
    PROCESS_COMMAND_CHARS,
    TMUX_SERVER_COMM,
    _int,
)


def _read_proc_file(pid_fd: int, name: str, limit: int = 65536) -> bytes:
    """Read one file under an opened `/proc/<pid>`, never through a link."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=pid_fd)
    try:
        return os.read(fd, limit)
    finally:
        os.close(fd)


def scope_processes(
    proc_root: Path,
    uid: int,
    now: float,
    *,
    exclude: frozenset[int] = frozenset(),
) -> list[dict[str, Any]]:
    """List non-kernel, non-tmux processes owned by real `uid` without following links.

    Raises `OSError` when `proc_root` itself cannot be listed; exiting processes are skipped.
    """
    boot = _boot_time(proc_root)
    ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    out: list[dict[str, Any]] = []
    for entry in os.scandir(proc_root):
        if not entry.name.isdigit():
            continue
        try:
            pid_fd = os.open(entry.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            status = _read_proc_file(pid_fd, "status").decode("utf-8", "replace")
            real_uid = next(
                (
                    line.split()[1]
                    for line in status.splitlines()
                    if line.startswith("Uid:") and len(line.split()) > 1
                ),
                None,
            )
            if real_uid is None or _int(real_uid, -1) != uid:
                continue
            raw = _read_proc_file(pid_fd, "stat").decode("utf-8", "replace")
            argv = _read_proc_file(pid_fd, "cmdline")
        except OSError:
            continue
        finally:
            os.close(pid_fd)
        pid = int(entry.name)
        # Split after the last `)` because `comm` may contain spaces or parens.
        fields = raw[raw.rfind(")") + 1 :].split()
        ppid = _int(fields[1], -1) if len(fields) > 1 else -1
        if not argv or pid == 2 or ppid == 2:
            continue
        comm = raw[raw.find("(") + 1 : raw.rfind(")")]
        if pid in exclude or comm == TMUX_SERVER_COMM:
            continue
        command = " ".join(a.decode("utf-8", "replace") for a in argv.split(b"\0") if a)
        start_ticks = _int(fields[19], 0) if len(fields) > 19 else 0
        started = boot + start_ticks / ticks if boot is not None else now
        out.append(
            {
                "pid": pid,
                "command": command[:PROCESS_COMMAND_CHARS],
                "started": int(started),
                "elapsed": max(0, int(now - started)),
            }
        )
    return out


def _boot_time(proc_root: Path) -> float | None:
    """Read `btime` from `/proc/stat` as epoch seconds."""
    try:
        with open(proc_root / "stat", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except OSError:
        return None
    return None


def child_parents(proc_root: Path) -> frozenset[int]:
    """Return every pid with at least one child from `/proc/<pid>/stat`."""
    parents: set[int] = set()
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return frozenset()
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            with open(os.path.join(entry.path, "stat"), encoding="utf-8", errors="replace") as f:
                raw = f.read()
        except OSError:
            continue
        fields = raw[raw.rfind(")") + 1 :].split()
        if len(fields) >= 2 and fields[1].isdigit():
            parents.add(int(fields[1]))
    return frozenset(parents)


def pane_running(*, dead: bool, command: str, pid: int, parents: frozenset[int]) -> bool:
    """Return True when a live tmux pane runs a non-shell command or owns a child."""
    if dead:
        return False
    return command not in IDLE_COMMANDS or pid in parents


def _previous_sha256(dfd: int, name: str) -> str | None:
    """Hash regular file `name` in `dfd` without following links, or return None."""
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=dfd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)
