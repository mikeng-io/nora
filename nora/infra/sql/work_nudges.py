"""Nudges sent with the write that records their work.

A writer notes its nudge on the connection it writes on, inside whichever transaction its caller
opened. The note leaves when that connection goes back to the pool after a commit, so no caller of
a larger transaction can send early, and a rollback drops it."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.work_nudges import WorkKind, WorkNudges, send_nudge

_OPTION = "work_nudges"
_NOTED, _COMMITTED = "nudges_noted", "nudges_committed"


def nudge_after_commit(
    conn: AsyncConnection, kind: WorkKind, key: str, at: datetime | None = None,
) -> None:
    """Send this nudge once the transaction open on `conn` has committed; an engine that sends
    none ignores it."""
    sync = conn.sync_connection
    if sync is not None and sync.get_execution_options().get(_OPTION) is not None:
        sync.info.setdefault(_NOTED, []).append((sync.get_transaction(), (kind, key, at)))


def nudges_of(engine: AsyncEngine) -> Any:
    """The nudges this engine's commits send, or None."""
    return engine.get_execution_options().get(_OPTION)


def send_after_commit(engine: AsyncEngine, nudges: WorkNudges) -> None:
    """Make every commit on `engine` send what its transaction noted."""
    engine.update_execution_options(**{_OPTION: nudges})
    sync = engine.sync_engine

    @sa.event.listens_for(sync, "commit")
    def keep(conn: sa.Connection) -> None:
        """Runs just before the commit itself, so what it keeps waits for the check-in."""
        # Notes of another transaction on this connection are of one that rolled back. A rollback
        # hook could not drop them: one that raises on a cancelled connection hides the cancel.
        if noted := conn.info.pop(_NOTED, None):
            committed = conn.info.setdefault(_COMMITTED, [])
            committed += [nudge for owner, nudge in noted if owner is conn.get_transaction()]

    @sa.event.listens_for(sync, "checkin")
    def leave(_dbapi: Any, record: Any) -> None:
        record.info.pop(_NOTED, None)
        for kind, key, at in dict.fromkeys(record.info.pop(_COMMITTED, ())):
            send_nudge(nudges, kind, key, at)
