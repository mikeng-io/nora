"""Scoped advisory locks that let eval runs on one host run side by side.

A run holds one of a few live slots, a shared lock on the source database it
reads, and an exclusive lock on a template only while it clones or rebuilds that
template. Replacing a source takes its lock exclusively, so it waits for no
reader and refuses while any run still reads it.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import time
from collections.abc import AsyncGenerator, Generator
from pathlib import Path

from sqlalchemy.engine import make_url

__all__ = [
    "EVAL_LOCK_DIR", "MAX_CONCURRENT_ENV", "EvalLockHeldError", "eval_live_slot",
    "live_slot_provenance", "live_slots_held", "max_live_slots", "source_db_lock",
    "source_lock_path", "template_clone_lock", "template_clone_lock_async",
]

# Resolve at call time so a test can point every lock at its own directory.
EVAL_LOCK_DIR = Path("/tmp")  # noqa: S108 -- host-wide advisory locks by design

MAX_CONCURRENT_ENV = "NORA_EVAL_MAX_CONCURRENT"
_DEFAULT_SLOTS = 2
#: Probes read every possible slot, so a run with a larger setting is still seen.
_SLOT_CEILING = 8
_POLL_SECONDS = 0.05
_LOOPBACK = frozenset({"", "localhost", "127.0.0.1", "::1"})


class EvalLockHeldError(RuntimeError):
    """An eval lock this step needs is held elsewhere, or its setting is invalid."""


def _open(path: Path, *, create: bool = True) -> int:
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
    return os.open(path, flags, 0o600)


def max_live_slots(value: str | None = None) -> int:
    """`NORA_EVAL_MAX_CONCURRENT`, 1 to 8, default 2. Anything else refuses."""
    raw = os.environ.get(MAX_CONCURRENT_ENV) if value is None else value
    if raw is None or raw == "":
        return _DEFAULT_SLOTS
    try:
        slots = int(raw)
    except ValueError:
        slots = 0
    if not 1 <= slots <= _SLOT_CEILING:
        raise EvalLockHeldError(
            f"{MAX_CONCURRENT_ENV} must be an integer from 1 to {_SLOT_CEILING}, got {raw!r}")
    return slots


def _slot_path(index: int) -> Path:
    return EVAL_LOCK_DIR / f"nora-eval-slot-{index}.lock"


def _slot_index(fd: int) -> int | None:
    held = os.fstat(fd)
    for index in range(_SLOT_CEILING):
        try:
            info = os.stat(_slot_path(index), follow_symlinks=False)
        except FileNotFoundError:
            continue
        if (info.st_dev, info.st_ino) == (held.st_dev, held.st_ino):
            return index
    return None


def _held(path: Path) -> bool:
    """Whether another descriptor holds `path`, without waiting or creating it."""
    try:
        fd = _open(path, create=False)
    except FileNotFoundError:
        return False
    try:
        # ponytail: the probe holds a free slot for microseconds; a run acquiring that slot at
        # the same instant moves to the next one and refuses only if every other is held.
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def live_slots_held(*, excluding: int | None = None) -> int:
    """How many live slots are held on this host, leaving out slot `excluding`."""
    return sum(_held(_slot_path(index)) for index in range(_SLOT_CEILING) if index != excluding)


def live_slot_provenance(fd: int) -> dict[str, int | None]:
    """The slot `fd` holds and how many sibling runs held one when this was read."""
    index = _slot_index(fd)
    return {"slot_index": index, "max_slots": max_live_slots(),
            "active_sibling_slots": live_slots_held(excluding=index)}


@contextlib.contextmanager
def eval_live_slot(*, max_slots: int | None = None, inherited: int | None = None) -> Generator[int]:
    """Hold one of the host's live eval slots without waiting; release on exit.

    `inherited` is a parent's slot descriptor: the child takes the same slot rather than a
    second one, and refuses a descriptor that is not a held slot."""
    limit = max_live_slots() if max_slots is None else max_live_slots(str(max_slots))
    if inherited is not None:
        fd = os.dup(inherited)
        try:
            if _slot_index(fd) is None:
                raise EvalLockHeldError("restore diagnostic inherited a descriptor that is no slot")
            try:
                # The parent's open file description already holds it, so this cannot block.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise EvalLockHeldError("restore diagnostic inherited another run's slot") from exc
            yield fd
        finally:
            os.close(fd)
        return
    for index in range(limit):
        fd = _open(_slot_path(index))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            continue
        try:
            yield fd
        finally:
            os.close(fd)  # closing the descriptor drops the flock
        return
    raise EvalLockHeldError(
        f"all {limit} eval slots under {EVAL_LOCK_DIR} (nora-eval-slot-0..{limit - 1}.lock) are "
        f"held; wait for a run to finish or raise {MAX_CONCURRENT_ENV}")


def _database_key(url: str) -> str:
    parsed = make_url(url)
    host = (parsed.host or "").lower()
    # One server answers to every loopback spelling, so they share one lock.
    address = ["loopback" if host in _LOOPBACK else host, parsed.port or 5432,
               parsed.database or ""]
    return hashlib.sha256(json.dumps(address).encode()).hexdigest()[:12]


def source_lock_path(source_url: str) -> Path:
    return EVAL_LOCK_DIR / f"nora-eval-source-{_database_key(source_url)}.lock"


@contextlib.contextmanager
def source_db_lock(source_url: str, *, exclusive: bool = False) -> Generator[None]:
    """Readers share a source; replacing or dropping it needs it alone. Never waits."""
    path = source_lock_path(source_url)
    fd = _open(path)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            database = make_url(source_url).database
            raise EvalLockHeldError(
                f"an eval run still reads {database!r} ({path})" if exclusive
                else f"{database!r} is being replaced or dropped ({path})") from exc
        yield
    finally:
        os.close(fd)


def _template_lock_path(template_url: str) -> Path:
    return EVAL_LOCK_DIR / f"nora-eval-tpl-{_database_key(template_url)}.lock"


def _try_exclusive(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _timed_out(template_url: str, timeout_seconds: float) -> EvalLockHeldError:
    return EvalLockHeldError(
        f"template {make_url(template_url).database!r} stayed locked by another eval run for "
        f"{timeout_seconds:g}s")


@contextlib.contextmanager
def template_clone_lock(template_url: str, *, timeout_seconds: float = 120.0) -> Generator[None]:
    """Hold a template alone for one short clone, build or read, waiting a bounded time."""
    fd = _open(_template_lock_path(template_url))
    try:
        deadline = time.monotonic() + timeout_seconds
        while not _try_exclusive(fd):
            if time.monotonic() >= deadline:
                raise _timed_out(template_url, timeout_seconds)
            time.sleep(_POLL_SECONDS)
        yield
    finally:
        os.close(fd)


@contextlib.asynccontextmanager
async def template_clone_lock_async(
    template_url: str, *, timeout_seconds: float = 120.0,
) -> AsyncGenerator[None]:
    """`template_clone_lock` for a coroutine: the wait yields to the event loop."""
    fd = _open(_template_lock_path(template_url))
    try:
        deadline = time.monotonic() + timeout_seconds
        while not _try_exclusive(fd):
            if time.monotonic() >= deadline:
                raise _timed_out(template_url, timeout_seconds)
            await asyncio.sleep(_POLL_SECONDS)
        yield
    finally:
        os.close(fd)
