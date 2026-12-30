"""Record inbound bridge events into Postgres atomically with their initial ingest work."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import EventSourceConflictError, SqlBridgeStore
from nora.platform.bridge.envelope import Envelope, canonical_digest
from nora.platform.bridge.rehydrate import message_from_dict

#: The `bridge_event.stream` of an event that came through `intake`; its `stream_id` is the
#: event's first-seen id, which is unique as the row's own key is.
INTAKE_STREAM = "intake"


@dataclass(frozen=True)
class RecordedEvent:
    """What recording an event found: its canonical id, whether this call recorded it, whether
    its work is still open, and whether the id was already held for another source."""

    event_id: str
    is_new: bool
    open_work: bool
    conflict: bool = False


async def record_event(
    store: SqlBridgeStore, conn: AsyncConnection, envelope: Envelope,
    *, work: bool = True,
) -> RecordedEvent:
    """Record a bridge event and its ingest work in the caller's transaction. Without `work` its
    caller hands it on itself."""
    try:
        event_id, is_new = await store.register_event(
            conn, event_id=envelope.event_id, platform=envelope.platform,
            account_key=envelope.account_key, source_key=envelope.source_key,
            source_digest=canonical_digest(envelope.source_key),
            kind=envelope.kind, stream=INTAKE_STREAM, stream_id=envelope.event_id,
            conversation_id=envelope.conversation_id,
            conversation_type=envelope.conversation_type, sender_id=envelope.sender_id,
            received_ms=envelope.received_ms, queued_ms=envelope.queued_ms,
            time_quality=envelope.time_quality, payload={"envelope": envelope.to_fields()},
            admission_rev=envelope.admission_rev)
    except EventSourceConflictError as held:
        open_work = await store.event_open_work(conn, held.event_ref)
        return RecordedEvent(held.event_ref, False, bool(open_work), conflict=True)
    if is_new and work:
        owed: dict[str, Any] = {"envelope": envelope.to_fields()}
        await store.enqueue_work(
            conn, event_id=event_id, kind="ingest", ordinal=0, platform=envelope.platform,
            account_key=envelope.account_key, conversation_id=envelope.conversation_id,
            payload=owed)
    return RecordedEvent(event_id, is_new, bool(await store.event_open_work(conn, event_id)))


async def record_intake_event(store: SqlBridgeStore, envelope: Envelope) -> RecordedEvent:
    """Record an event handed over through `intake`, in a transaction of its own."""
    async with store._engine.begin() as conn:
        return await record_event(store, conn, envelope)


async def hand_on_once(
    store: SqlBridgeStore, envelope: Envelope,
    hand_on: Callable[[NormalizedMessage], Awaitable[None]],
) -> RecordedEvent:
    """Record an event and hand its message on in this process, where no queue of work is run for
    its platform. A stop in between leaves it `uncertain`, and it is never handed on again."""
    async with store._engine.begin() as conn:
        recorded = await record_event(store, conn, envelope, work=False)
        if recorded.is_new:
            await store.set_event_state(conn, recorded.event_id, "uncertain")
    if recorded.is_new and envelope.message is not None:
        await hand_on(message_from_dict(envelope.message))
        async with store._engine.begin() as conn:
            await store.set_event_state(conn, recorded.event_id, "done")
    return recorded
