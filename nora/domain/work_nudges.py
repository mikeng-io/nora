"""A nudge says that recorded work waits here, due then, so the loop that owns it looks before its
own interval ends. It carries no content and decides nothing: a nudge too many finds nothing, and
a lost one is made good by the loop's interval. The deployment-lane decision record calls this a
wake; in Nora's cognition a wake is a reflection pass, so here it has a name of its own."""

from __future__ import annotations

import logging
from datetime import datetime
from enum import StrEnum
from typing import Protocol

log = logging.getLogger("nora.domain.work_nudges")


class WorkKind(StrEnum):
    """What waits, and what its key names. One loop owns each kind."""

    ROOM = "room"  # a room's owed ingest and turns: `platform:conversation`
    DUE_TIME = "due_time"  # a review time, deadline, expiry or reminder to publish: the unit
    REMINDER = "reminder"  # a due intention to deliver: the unit
    REFLECTION = "reflection"  # changes a reflection pass may take: the unit
    JOB_RESULT = "job_result"  # a finished job to deliver: its backend's id for it
    SIGN_IN_CODE = "sign_in_code"  # a requested code to send: the challenge's id


class WorkNudges(Protocol):
    def send(self, kind: WorkKind, key: str, at: datetime | None = None) -> None:
        """Work of `kind` waits under `key`, due at `at` or now. Call it once the work is
        committed."""
        ...


def send_nudge(
    nudges: WorkNudges | None, kind: WorkKind, key: str, at: datetime | None = None,
) -> None:
    """Send one nudge. A failure is logged and dropped, because the work already stands."""
    if nudges is None:
        return
    try:
        nudges.send(kind, key, at)
    except Exception as exc:  # noqa: BLE001 — the loop's own interval still finds the work
        log.warning("%s nudge not sent (%s)", kind.value, type(exc).__name__)
