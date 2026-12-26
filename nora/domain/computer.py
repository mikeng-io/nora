"""Workspace scopes and sandbox results. Distinguish a rejected operation from an unavailable
computer and supply an actionable reason for either. A command that exited non-zero is still
`ok`, with its exit code; never an empty success.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class SandboxStatus(StrEnum):
    OK = "ok"
    NOTHING_FOUND = "nothing_found"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


#: Prime every operation label because a missing series hides operations until their first call.
COMPUTER_OPS: tuple[str, ...] = (
    "run", "read", "write", "edit", "files", "fetch", "put", "state",
)

#: Audit failure stages also name the series to prime at startup.
COMPUTER_AUDIT_STAGES: tuple[str, ...] = (
    "blob", "row", "session", "lease", "export", "media",
)


class ComputerCallObserver(Protocol):
    """Runtime and probe observations without a metrics dependency. A valid reply counts as
    answered even when the requested operation fails.
    """

    def call(self, op: str, status: str, answered: bool) -> None: ...

    def probe(self, answered: bool) -> None: ...


EVAL_SCOPE_PREFIX = "e7a1c0de"


def is_eval_computer_scope(scope: str) -> bool:
    return (
        len(scope) == 32 and scope.startswith(EVAL_SCOPE_PREFIX)
        and all(c in "0123456789abcdef" for c in scope)
    )


def _production_scope(key: str) -> str:
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    while digest.startswith(EVAL_SCOPE_PREFIX):
        digest = hashlib.sha256(digest.encode()).hexdigest()[:32]
    return digest


def computer_scope(platform: str, conversation_id: str) -> str:
    """Legacy room hash, retained only for migration and historical provenance.
    Group turns use computer_unit_scope; no raw platform ID reaches the VM.
    """
    return _production_scope(f"{platform}:{conversation_id}")


def computer_unit_scope(unit: str) -> str:
    """Opaque group workspace key, from the exact policy unit name."""
    return _production_scope(f"unit:{unit}")


#: Derive the id from both person and anchor unit so transports share only the same private
#: workspace.
DM_SCOPE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "nora/computer/dm-scope")


def dm_scope_id(person_id: str, anchor_unit: str) -> str | None:
    """Return None if either half is empty. A person alone or a guessed unit cannot define a
    private DM scope.
    """
    if not person_id or not anchor_unit:
        return None
    return str(uuid.uuid5(DM_SCOPE_NAMESPACE, f"{person_id}:{anchor_unit}"))


def computer_dm_scope(dm_scope_id: str) -> str:
    """Build a workspace key from the opaque DM id. Admission owns the person and unit binding."""
    return _production_scope(f"dm:{dm_scope_id}")


@dataclass(frozen=True)
class RunResult:
    status: SandboxStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    duration_ms: int | None = None
    reason: str | None = None
    #: False when computerd never answered the request itself (a refused or
    #: timed-out connection): the command may still be running on the guest.
    #: The queue terminalizes such an exit only after observing guest quiet.
    answered: bool = True


@dataclass(frozen=True)
class FileResult:
    status: SandboxStatus
    content: str = ""
    binary: bool = False
    size: int | None = None
    sha256: str | None = None
    truncated: bool = False
    lines_total: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class FileEntry:
    path: str
    size: int


@dataclass(frozen=True)
class ListResult:
    status: SandboxStatus
    entries: tuple[FileEntry, ...] = field(default_factory=tuple)
    truncated: bool = False
    reason: str | None = None


@dataclass(frozen=True)
class BytesResult:
    """`sha256` is computed by the CALLER's side on the bytes it received,
    never taken from the VM's claim."""

    status: SandboxStatus
    data: bytes = b""
    sha256: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class BrowseOutcome:
    """Browser task outcome with action count and final URL. The reason distinguishes budget
    exhaustion from a handoff requiring a person.
    """

    status: str
    answer: str = ""
    reason: str = ""
    url: str = ""
    steps: int = 0
    needs_human: bool = False
    # Scoped-tab binding: the computer task that owns the tab this outcome
    # ran on, and the browser target id. Empty on the shared-VM path.
    task_id: str = ""
    tab: str = ""
    #: True when the outcome came from an exit whose effects were not
    #: confirmed ended (a dead connection, a task cut at its time limit):
    #: the queue terminalizes it only after observing guest quiet.
    uncertain: bool = False


@dataclass(frozen=True)
class OpResult:
    """`sha256` is what the file holds after the write; `previous_sha256`
    what it held just before (None: there was no regular file there). The
    pair is the audit's before and after."""

    status: SandboxStatus
    size: int | None = None
    sha256: str | None = None
    reason: str | None = None
    previous_sha256: str | None = None


@dataclass(frozen=True)
class StateFile:
    """One recently changed file in a scope: `mtime` is UTC-aware."""

    path: str
    size: int
    mtime: datetime


@dataclass(frozen=True)
class TmuxSession:
    """One tmux session in a scope. `running` is true when a pane has a
    foreground command that is not a shell at its prompt: a job, as opposed
    to a shell left open. `created` is UTC-aware."""

    name: str
    created: datetime
    attached: bool
    running: bool


@dataclass(frozen=True)
class ScopeProcess:
    """A scope user's process, including jobs started outside the tools. Commands are capped at
    80 characters and elapsed time is in seconds at the UTC observation.
    """

    pid: int
    command: str
    started: datetime
    elapsed_seconds: int


@dataclass(frozen=True)
class StateResult:
    """A None tmux or process list means unknown. Skip expiry because the session may still hold
    a live job. A truncated walk may miss newer files.
    """

    status: SandboxStatus
    files: tuple[StateFile, ...] = ()
    files_truncated: bool = False
    tmux: tuple[TmuxSession, ...] | None = None
    tmux_reason: str | None = None
    reason: str | None = None
    #: Every process the scope's user owns, newest first, at most 20
    #: (`processes_truncated` when there were more). None when they could not
    #: be read (`processes_reason`): unknown, never «none running».
    processes: tuple[ScopeProcess, ...] | None = None
    processes_truncated: bool = False
    processes_reason: str | None = None
    #: What computerd reports of the scope's browser (`{"running", "started",
    #: "attached"}`), or None when the answer carried none — unknown, never
    #: «no browser». A capture or stop's confirmation reads it.
    browser: Mapping[str, object] | None = None
    #: None means the guest omitted the run count. Managed browser processes are infrastructure,
    #: so exclude them.
    runs: int | None = None


def anything_running(state: StateResult) -> bool | None:
    """A busy pane, user process or executing guest call proves activity. Return None if none
    shows work and any source was unreadable.
    """
    tmux_running = state.tmux is not None and any(t.running for t in state.tmux)
    pending_actions = (state.browser or {}).get("pending_actions", 0)
    if (tmux_running or state.processes or (state.runs or 0) > 0
            or (isinstance(pending_actions, int) and pending_actions > 0)):
        return True
    if (state.tmux is None or state.processes is None
            or not isinstance(pending_actions, int)):
        return None
    return False


@dataclass(frozen=True)
class ComputerToolSettings:
    """Composition supplies these bounds because agents cannot import configuration. Empty
    limits send no overrides. Computerd ignores the reserved per-command limits.
    """

    # What a tool's result adds about a computer that is not the one the tools' texts tell of.
    about: str = ""
    run_timeout_seconds: int = 120
    max_run_timeout_seconds: int = 900
    max_output_chars: int = 8000
    max_read_chars: int = 20000
    # `computer_export` / `computer_import`: the largest file either moves.
    export_max_bytes: int = 25 * 1024 * 1024
    import_max_bytes: int = 25 * 1024 * 1024
    limits: tuple[tuple[str, int], ...] = ()
    # Sessions (`[computer.sessions]`): an open session with no computer call
    # for `idle_after_minutes` and no tmux job running is shown `idle`; an
    # expired one is shown `lapsed` for `lapsed_visible_hours`.
    idle_after_minutes: int = 30
    lapsed_visible_hours: int = 24
