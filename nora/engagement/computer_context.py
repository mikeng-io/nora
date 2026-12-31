"""Check room activity in the database before contacting the VM so inactive rooms incur no machine
reads. Cache good reads per room and fall back to database facts with an explicit warning on
timeout. Never raises: a failure is logged, counted and read as no block."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from nora.domain.clearance import Clearance
from nora.domain.computer import SandboxStatus, StateResult, anything_running, computer_unit_scope
from nora.domain.computer_context import (
    ComputerContextCaps,
    ComputerView,
    LinkLine,
    RoomTasks,
    RunLine,
    SessionLine,
    TabLine,
    TaskLine,
)
from nora.domain.computer_events import ComputerEvent, ComputerEventStore
from nora.domain.computer_rooms import OpenWork, open_work, row_rooms, task_rooms
from nora.domain.computer_sessions import (
    COMMAND_CHARS,
    EXPIRED,
    ComputerSession,
    ComputerSessionStore,
    cut,
    derive_progress,
    shown_status,
)
from nora.domain.computer_tasks import ComputerTask
from nora.domain.ports import SandboxRuntime

log = logging.getLogger("nora.computer.context")

#: The recent audit rows read for the gate and the recent runs.
EVENTS_READ = 200
#: The sessions read (open and expired, newest first).
SESSIONS_READ = 20
#: One session's rows read for its progress.
SESSION_EVENTS_READ = 500


@dataclass(frozen=True)
class _Machine:
    """The place's own computer as it was read, or why nothing of it is told."""

    state: StateResult | None = None
    read_at: datetime | None = None
    #: It is also that of rooms which are closed here (`OpenWork.shares_with_closed_rooms`).
    shared: bool = False


class ComputerContextReader:
    def __init__(
        self, *, sessions: ComputerSessionStore, events: ComputerEventStore,
        runtime: SandboxRuntime, caps: ComputerContextCaps,
        clock: Callable[[], datetime], metrics: object,
        unit_for: Callable[[str, str], str | None] | None = None,
        # Use the same canonical room partition as scoped execution. When set it wins over
        # `unit_for`, so a DM renders its own scope's block, never a group unit's.
        scope_for: Callable[[str, str, str], str] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        # The scoped runtime's queue, by room and by id, and tab stores ([computer.scoped]):
        # when wired, the block carries queued/running tasks and task-owned
        # tabs. `None` keeps the shared-VM block exactly as before.
        room_tasks: RoomTasks | None = None, tasks: Any = None, tabs: Any = None,
        browser_idle_after: timedelta | None = None,
    ) -> None:
        self._unit_for = unit_for
        self._scope_for = scope_for
        self._sessions = sessions
        self._events = events
        self._runtime = runtime
        self._caps = caps
        self._clock = clock
        self._metrics = metrics
        self._monotonic = monotonic
        self._room_tasks = room_tasks
        self._tasks = tasks
        self._tabs = tabs
        self._browser_idle_after = browser_idle_after
        # scope -> (read at monotonic, a good read, the read's own time).
        # One process, rooms in the tens, entries overwritten per room:
        # bounded by the rooms that use it.
        self._cache: dict[str, tuple[float, StateResult, datetime]] = {}
        #: room -> observation number: how many blocks were built for it, the block's revision
        #: mark. Of the room, for a computer's own would count what other rooms do.
        self._revisions: dict[str, int] = {}

    def _inc(self, name: str, **labels: object) -> None:
        inc = getattr(self._metrics, "inc", None)
        if inc is not None:
            inc(name, **labels)

    async def _state(self, scope: str) -> tuple[StateResult, datetime] | None:
        """Return state with its read time from a fresh cache or bounded read, else None."""
        hit = self._cache.get(scope)
        if hit is not None and self._monotonic() - hit[0] < self._caps.state_cache_seconds:
            return hit[1], hit[2]
        try:
            state = await asyncio.wait_for(
                self._runtime.state(scope=scope), self._caps.read_timeout_seconds,
            )
        except TimeoutError:
            self._inc("nora_computer_context_machine_unread_total", reason="timeout")
            return None
        if state.status is not SandboxStatus.OK:
            self._inc("nora_computer_context_machine_unread_total", reason="unavailable")
            return None
        read_at = self._clock()
        self._cache[scope] = (self._monotonic(), state, read_at)
        return state, read_at

    def invalidate(self, scope: str) -> None:
        """Drop a cached machine read: a mutating segment landed on `scope`,
        so the next turn's block re-reads, not serves what it had."""
        self._cache.pop(scope, None)

    async def read(self, *, platform: str, conversation_id: str, clearance: Clearance | None,
                   unit: str, conversation_type: str = "group") -> ComputerView | None:
        """The work that `clearance` opens, of the place and of its `unit`; None where nobody
        could tell who is there."""
        work = open_work(
            clearance, own=self._scope(platform, conversation_id, conversation_type),
            unit=computer_unit_scope(unit) if unit else "")
        if work is None or not work.scopes:
            return None
        try:
            return await self._read(f"{platform}:{conversation_id}", work)
        except Exception:
            log.exception("computer context read failed; rendering no block")
            self._inc("nora_errors_total", stage="computer_context", platform=platform)
            return None

    def _scope(self, platform: str, conversation_id: str,
               conversation_type: str) -> str:
        if self._scope_for is not None:
            try:
                return self._scope_for(platform, conversation_id, conversation_type) or ""
            except Exception:
                log.exception("computer scope resolution failed")
                return ""
        unit = self._unit_for(platform, conversation_id) if self._unit_for else None
        return computer_unit_scope(unit) if unit else ""

    async def _machine(self, work: OpenWork) -> _Machine:
        if work.shares_with_closed_rooms or await self._sessions.used_beside(
                scope=work.own, rooms=work.rooms):
            return _Machine(shared=True)
        got = await self._state(work.own)
        return _Machine() if got is None else _Machine(*got)

    async def _read(self, room: str, work: OpenWork) -> ComputerView | None:
        within: dict[str, Any] = {"scopes": work.scopes, "rooms": work.rooms}
        now = self._clock()
        caps = self._caps
        rows = work.kept(await self._events.for_scope(
            **within, since=now - timedelta(days=caps.active_days), limit=EVENTS_READ,
        ), row_rooms, source="computer_events")
        # Asking what was done is no work.
        used = any(r.actor != "sweeper" and r.tool != "computer_session_list" for r in rows)
        task_rows: list[ComputerTask] = []
        tasks_unavailable = False
        if self._room_tasks is not None:
            try:
                task_rows = work.kept(
                    await self._room_tasks.open_in_rooms(**within, limit=8),
                    lambda t: task_rooms(t.origin), source="computer_tasks")
            except Exception:
                log.exception("computer tasks read failed")
                task_rows = []
                # A wired store that could not be read renders
                # `unavailable`, never a guessed empty queue.
                tasks_unavailable = True
        sessions = work.kept(await self._sessions.for_scope(**within, limit=SESSIONS_READ),
                             row_rooms, source="computer_sessions")
        open_rows = [s for s in sessions if s.status != EXPIRED]
        lapsed_rows = [
            s for s in sessions
            if s.status == EXPIRED and s.expired_at is not None
            and now - s.expired_at <= caps.lapsed_visible
        ]
        # A live queue row IS activity, even before its first audit event lands.
        if not used and not task_rows and not open_rows and not lapsed_rows:
            return _perhaps_more(now, caps) if work.unread else None
        machine = await self._machine(work)
        state = machine.state
        tmux = state.tmux if state is not None else None
        processes = state.processes if state is not None else None
        # A tmux job or ANY process on the computer (a `nohup … &` job has no tmux session).
        # None: unknown, never «none running».
        running = anything_running(state) if state is not None else None
        cutoff = now - timedelta(days=caps.recent_file_days)
        files = tuple(f for f in state.files if f.mtime >= cutoff) if state is not None else ()

        async def line(s: ComputerSession) -> SessionLine:
            shown = shown_status(s, now=now, idle_after=caps.idle_after,
                                 lapsed_visible=caps.lapsed_visible,
                                 tmux_running=False if s.status == EXPIRED
                                 else running if s.workspace_scope == work.own else None)
            try:
                mine = work.kept(await self._events.for_session(
                    session_id=s.id, rooms=work.rooms, limit=SESSION_EVENTS_READ,
                ), row_rooms, source="computer_events")
                progress = derive_progress(mine, capped=len(mine) >= SESSION_EVENTS_READ)
            except Exception:
                log.exception("computer session progress read failed")
                progress = None
            return SessionLine(session=s, shown=shown, progress=progress)

        # Progress is read only for the sessions the caps will show, all at once.
        shown_open = open_rows[: caps.max_open_sessions]
        shown_lapsed = lapsed_rows[: caps.max_lapsed_sessions]
        lines = await asyncio.gather(*(line(s) for s in (*shown_open, *shown_lapsed)))
        open_lines = (*lines[: len(shown_open)],
                      *(SessionLine(s, "active", None)
                        for s in open_rows[caps.max_open_sessions:]))
        lapsed_lines = (*lines[len(shown_open):],
                        *(SessionLine(s, "lapsed", None)
                          for s in lapsed_rows[caps.max_lapsed_sessions:]))
        tasks: tuple[TaskLine, ...] | None = None
        tabs: tuple[TabLine, ...] | None = None
        of = {room for event in rows for room in row_rooms(event)}
        of |= {room for held in (*open_rows, *lapsed_rows) for room in row_rooms(held)}
        of |= {room for task in task_rows for room in task_rooms(task.origin)}
        tabs_unavailable = False
        if self._room_tasks is not None and not tasks_unavailable:
            try:
                tasks = tuple(TaskLine(
                    # The FULL id: `task=` on web_browse/capture/cancel
                    # parses the whole UUID — a cut handle answers not-a-task.
                    task_id=str(t.id), kind=t.kind, status=t.status,
                    created=t.created_at,
                    note=cut(str(t.result.get("note") or t.result.get("reason") or ""),
                             60)) for t in task_rows)
            except Exception:
                log.exception("computer tasks read failed")
                tasks = None
                tasks_unavailable = True
        instance_read = getattr(self._runtime, "instance", None)
        instances = await _instances(instance_read, work)
        if self._tabs is not None:
            try:
                tab_rows = work.kept(await self._tabs.for_rooms(**within, limit=8),
                                     lambda t: t.rooms, source="browser_tasks")
                idle = self._browser_idle_after
                owners: dict[str, ComputerTask | None] = {}
                if self._tasks is not None:
                    for t in tab_rows:
                        key = str(t.detail.get("segment_id") or "")
                        if key not in owners:
                            try:
                                owners[key] = await self._tasks.get(UUID(key)) if key else None
                            # An unreadable owner is unknown, not absent.
                            except Exception:  # noqa: BLE001
                                owners[key] = None

                def _line(t: Any) -> TabLine:
                    instance = instances.get(t.scope)
                    owner = owners.get(str(t.detail.get("segment_id") or ""))
                    why = str((t.detail or {}).get("close_reason") or "")
                    if (not why and instance is not None
                            and t.instance != instance):
                        why = "the VM instance changed"
                    return TabLine(
                        task_id=str(t.task_id), url=cut(t.last_url, 80),
                        title=cut(t.last_title, 60),
                        # A row bound to a DEAD instance is expired whatever
                        # the sweep has had time to write — the block renders
                        # the live instance's tabs only.
                        status=("unavailable" if t.status == "open" and instance_read is not None
                                and instance is None else "expired" if t.status == "open"
                                and instance is not None
                                and t.instance != instance else t.status),
                        via=t.via,
                        last_activity=t.last_activity_at,
                        expires_in=((t.last_activity_at + idle - now).total_seconds()
                                    if idle is not None and t.status == "open"
                                    and (instance_read is None or t.instance == instance)
                                    else None),
                        reason=cut(why, 60),
                        last_op=(cut(str((owner.payload or {}).get("tool")
                                         or owner.kind), 40)
                                 if owner is not None else ""),
                        last_result=(cut(owner.status, 20)
                                     if owner is not None else ""),
                    )

                tabs = tuple(_line(t) for t in tab_rows)
                of |= {room for t in tab_rows for room in t.rooms}
            except Exception:
                log.exception("browser tabs read failed")
                tabs = None
                tabs_unavailable = True
        self._revisions[room] = self._revisions.get(room, 0) + 1
        return ComputerView(
            now=now, caps=caps, open_sessions=tuple(open_lines),
            lapsed_sessions=tuple(lapsed_lines),
            tmux=tmux, processes=processes,
            processes_truncated=state.processes_truncated if state is not None else False,
            files=files, runs=_runs(rows), links=_links(rows),
            tasks=tasks, tabs=tabs,
            tasks_unavailable=tasks_unavailable,
            tabs_unavailable=tabs_unavailable,
            instance=instances.get(work.own), state_at=machine.read_at,
            revision=self._revisions[room],
            machine_read=state is not None, machine_shared=machine.shared, unread=work.unread,
            rooms=frozenset(of),
        )


async def _instances(read: Any, work: OpenWork) -> dict[str, str | None]:
    """Which machine each computer of `work` runs on now; None where that could not be read."""
    found: dict[str, str | None] = {}
    for scope in work.scopes if read is not None else ():
        try:
            found[scope] = await read(scope)
        except Exception:  # noqa: BLE001 - an unreadable identity is absent, never raised
            found[scope] = None
    return found


def _perhaps_more(now: datetime, caps: ComputerContextCaps) -> ComputerView:
    """Nothing was found and not everything could be looked at."""
    return ComputerView(now=now, caps=caps, tmux=(), processes=(), unread=True)


def _runs(rows: list[ComputerEvent]) -> tuple[RunLine, ...]:
    """The `computer_run` calls among `rows`, newest first, from their two rows."""
    finished = {r.operation_id: r for r in rows if r.phase == "finished"}
    out: list[RunLine] = []
    for r in rows:  # newest first already
        if r.tool != "computer_run" or r.phase != "started":
            continue
        done = finished.get(r.operation_id)
        raw = done.result.get("exit_code") if done is not None else None
        exit_code = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
        out.append(RunLine(
            command=cut(str(r.request.get("command", "")), COMMAND_CHARS),
            exit_code=exit_code, finished=done is not None, at=r.started_at,
        ))
    return tuple(out)


def _links(rows: list[ComputerEvent]) -> tuple[LinkLine, ...]:
    """Keep only the newest successful link per artifact, newest first."""
    started = {r.operation_id: r for r in rows if r.phase == "started"}
    out: list[LinkLine] = []
    seen: set[str] = set()
    for r in rows:  # newest first already
        if r.tool != "computer_export" or r.phase != "finished" or r.status != "ok":
            continue
        artifact_id, url = r.result.get("artifact_id"), r.result.get("url")
        if not isinstance(artifact_id, str) or not isinstance(url, str) or artifact_id in seen:
            continue
        seen.add(artifact_id)
        asked = started.get(r.operation_id)
        path = asked.request.get("path") if asked is not None else None
        out.append(LinkLine(
            artifact_id=artifact_id, url=url, title=str(r.result.get("title") or ""),
            path=path if isinstance(path, str) else "",
            revised=r.result.get("revised") is True, at=r.finished_at or r.created_at,
        ))
    return tuple(out)
