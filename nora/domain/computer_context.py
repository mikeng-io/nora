"""Rebuild from live workspace state and stored activity at each turn so the view cannot go
stale.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from nora.domain.computer import ScopeProcess, StateFile, TmuxSession
from nora.domain.computer_sessions import ComputerSession, SessionProgress, ShownStatus
from nora.domain.computer_tasks import ComputerTask


@dataclass(frozen=True)
class ComputerContextCaps:
    """`[computer.context]` plus the session windows the block reads with.
    `max_tokens` is the block BODY's ceiling, estimated conservatively."""

    active_days: int = 7
    recent_file_days: int = 7
    max_open_sessions: int = 5
    max_lapsed_sessions: int = 3
    max_tmux: int = 5
    max_processes: int = 5
    max_files: int = 8
    max_runs: int = 5
    max_links: int = 3
    max_tokens: int = 400
    read_timeout_seconds: float = 1.5
    state_cache_seconds: float = 30.0
    idle_after: timedelta = timedelta(minutes=30)
    lapsed_visible: timedelta = timedelta(hours=24)


@dataclass(frozen=True)
class SessionLine:
    """One session as the block shows it. `progress` is None when its audit
    rows could not be read."""

    session: ComputerSession
    shown: ShownStatus
    progress: SessionProgress | None


@dataclass(frozen=True)
class RunLine:
    """One recent `computer_run`: its command (cut), its exit code (None:
    it did not finish, or has not yet), and when it started."""

    command: str
    exit_code: int | None
    finished: bool
    at: datetime


@dataclass(frozen=True)
class LinkLine:
    """A room's exported link and its source path. Revisions reuse the artifact id to preserve
    the URL.
    """

    artifact_id: str
    url: str
    title: str
    path: str
    revised: bool
    at: datetime


@dataclass(frozen=True)
class TaskLine:
    """A scoped execution task with its short control id, current state and completion note."""

    task_id: str
    kind: str
    status: str
    created: datetime
    note: str = ""


@dataclass(frozen=True)
class TabLine:
    """Tab ownership, last observation and latest tool result. A dead VM invalidates the binding
    even without a recorded close.
    """

    task_id: str
    url: str
    title: str
    status: str
    via: str
    last_activity: datetime
    expires_in: float | None = None
    reason: str = ""
    last_op: str = ""
    last_result: str = ""


@dataclass(frozen=True)
class ComputerView:
    """Leave sessions and runs uncapped so the renderer can report omissions. Files are bounded
    and tmux is None when unreadable.
    """

    now: datetime
    caps: ComputerContextCaps
    open_sessions: tuple[SessionLine, ...] = ()
    lapsed_sessions: tuple[SessionLine, ...] = ()
    tmux: tuple[TmuxSession, ...] | None = None
    #: Every process the room's user owns, newest first; None: not read.
    processes: tuple[ScopeProcess, ...] | None = None
    processes_truncated: bool = False
    files: tuple[StateFile, ...] = ()
    runs: tuple[RunLine, ...] = ()
    links: tuple[LinkLine, ...] = ()
    tasks: tuple[TaskLine, ...] | None = None
    tabs: tuple[TabLine, ...] | None = None
    #: A wired store that could not be READ is `unavailable`, never a
    #: guessed empty list: the renderer says so explicitly.
    tasks_unavailable: bool = False
    tabs_unavailable: bool = False
    #: The VM instance the block's state and tabs were verified against —
    #: typed provenance: an `instance` change means every handle in this
    #: block was minted on a dead VM.
    instance: str | None = None
    #: When the machine state was actually read — its own observation time,
    #: never the turn's: a cached state stamps the read it serves, so the
    #: block can never show a fresh "checked just now" on a stale answer.
    state_at: datetime | None = None
    #: The reader's per-scope observation counter: it moves on every read
    #: this block was built from — two blocks carrying the same number saw
    #: the same observation.
    revision: int = 0
    machine_read: bool = True
    #: The computer is also that of rooms which are closed here, so its jobs and files are not told.
    machine_shared: bool = False
    #: The rooms whose work this tells of.
    rooms: frozenset[str] = frozenset()
    #: Who may know what could not all be read, so there may be more than this.
    unread: bool = False


@runtime_checkable
class RoomTasks(Protocol):
    """What is queued or running on Nora's computers, by the rooms it is from."""

    async def open_in_rooms(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[ComputerTask]:
        """Unfinished tasks on the computers `scopes` whose every room is among `rooms`
        (`platform:conversation_id`), oldest first."""
        ...
