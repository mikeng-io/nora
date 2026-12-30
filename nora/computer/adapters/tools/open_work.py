"""What the computer's tools may tell, go on with or stop for whoever is here."""

from __future__ import annotations

import logging
from uuid import UUID

from nora.computer.adapters.tools.shared import (
    _COMPUTER_NO_SUCH_TAB,
    _COMPUTER_WHO_IS_HERE,
    _SESSION_EVENTS_READ,
)
from nora.domain.computer import anything_running
from nora.domain.computer_events import ComputerEvent
from nora.domain.computer_rooms import OpenWork, row_rooms
from nora.domain.computer_tasks import ComputerTask
from nora.memory import note_rooms

log = logging.getLogger("nora.tools")


async def job_running(deps, work: OpenWork) -> bool | None:
    """Whether a job runs on this place's computer; None where that cannot be read, or where the
    job may be of a room that is closed to whoever is here."""
    if work.shares_with_closed_rooms:
        return None
    try:
        if await deps.computer_sessions.used_beside(scope=work.own, rooms=work.rooms):
            return None
    except Exception:
        log.exception("computer sessions read failed")
        return None
    return anything_running(await deps.computer.state(scope=work.own))


async def tab_refusal(deps, work: OpenWork | None, task: UUID) -> dict[str, object] | None:
    """Why whoever is here may not use a task's browser tab, or None where they may."""
    if work is None:
        return dict(_COMPUTER_WHO_IS_HERE)
    try:
        if deps.browser_manager is not None and await owns_tabs(deps, work, task):
            return None
    except Exception:
        log.exception("browser tab read failed")
        return {
            "status": "unavailable",
            "reason": "the browser tabs could not be read",
            "note": "I couldn't read my browser's tabs just now, and nothing was done. Say so.",
        }
    return dict(_COMPUTER_WHO_IS_HERE if work.unread else _COMPUTER_NO_SUCH_TAB)


def session_events(deps, work: OpenWork):
    computer_events = deps.computer_events

    async def events_of(session_id: UUID) -> list[ComputerEvent] | None:
        if computer_events is None:
            return None
        try:
            return work.kept(await computer_events.for_session(
                session_id=session_id, rooms=work.rooms, limit=_SESSION_EVENTS_READ,
            ), row_rooms, source="computer_events")
        except Exception:
            log.exception("computer session events read failed")
            return None

    return events_of


async def owns_tabs(deps, work: OpenWork, task: UUID) -> bool:
    """Whether a task has browser tabs here, and whoever is here may know of them."""
    rooms = await deps.browser_manager.tab_rooms(work.own, task)
    if not work.permits(rooms, source="browser_tasks"):
        return False
    note_rooms(rooms)  # What is read in such a tab goes on from their work.
    return True


async def close_owned_tabs(deps, work: OpenWork, row: ComputerTask) -> tuple[int, bool]:
    """Close the tabs of a cancelled browse task: how many were, -1 where one could not be
    confirmed, and whether one was left because it is not theirs to close, whatever the task
    asked for."""
    manager, scope = deps.browser_manager, work.own
    owner = (row.payload.get("args") or {}).get("task") or row.result.get("task")
    closed, left = 0, False
    try:
        for task in {owner} if owner else await manager.tasks_for_segment(scope, row.id):
            if not await owns_tabs(deps, work, UUID(str(task))):
                left = True
                continue
            count = await manager.close_task(scope, task, reason="the task was cancelled")
            if count < 0:
                return -1, left
            closed += count
    except Exception:
        log.exception("browser cancellation could not confirm owned targets")
        return -1, left
    return closed, left
