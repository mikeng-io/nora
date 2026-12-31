"""Enqueue the turn for an admitted tag, a verified room command or a portal message."""

from __future__ import annotations

import uuid
from typing import Any

from nora.app.bridge_payloads import _decision_dict
from nora.domain.engagement import QUIET_LOOK
from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision
from nora.platform.bridge.rehydrate import message_to_dict

#: A portal message is said to Nora alone: it is always answered.
PORTAL_DECISION = EngageDecision(engage=True, reason="portal_message")


def turn_payload(
    *, tag_id: str, message: NormalizedMessage, row_id: int, decision: Any, occasion: str,
    stream: Any = None, stream_id: Any = None,
) -> dict[str, Any]:
    """What a `turn` row carries for the message it answers."""
    return {
        "tag_id": tag_id,
        "stream": stream,
        "stream_id": stream_id,
        "message": message_to_dict(message),
        "message_row_id": row_id,
        "decision": _decision_dict(decision),
        "occasion": occasion,
        "admission": None,
    }


async def enqueue_downstream(
    conn: Any, *, store: Any, work: Any, envelope: Any, message: Any,
    decision: Any, row_id: Any, room_command: Any,
    downstream: dict[str, Any], looks: Any = None,
) -> bool:
    """Return whether the enqueued turn was a room command. `looks`: `QuietLooks`, when on."""
    # ONE command-recognition rule for both ingress paths: the predicate the
    # live dispatcher is handed at composition, over the VERIFIED normalized
    # message — a bare `!!!member` never waits on the engage gate.
    command = room_command is not None and room_command(message)
    if command or decision.engage:
        tag_id = uuid.uuid4().hex[:12]
        await store.set_event_state(
            conn, envelope.event_id, "done", tag_id=tag_id)
        await store.enqueue_work(
            conn, event_id=envelope.event_id, kind="turn",
            ordinal=1, platform=work.platform,
            account_key=work.account_key,
            conversation_id=work.conversation_id,
            payload={
                **turn_payload(
                    tag_id=tag_id, message=message, row_id=row_id, decision=decision,
                    # The explicit-command occasion survives durable rehydration.
                    occasion="room_command" if command else "tag",
                    stream=work.payload.get("stream"),
                    stream_id=work.payload.get("stream_id"),
                ),
                **downstream,
            })
    elif looks is not None and (due_at := looks.owed(message, decision)) is not None:
        # Once for each message, by the table's own key.
        await store.enqueue_work(
            conn, event_id=envelope.event_id, kind=QUIET_LOOK, ordinal=0, platform=work.platform,
            account_key=work.account_key, conversation_id=work.conversation_id, due_at=due_at,
            payload={**turn_payload(
                tag_id=uuid.uuid4().hex[:12], message=message, row_id=row_id, decision=decision,
                occasion=QUIET_LOOK), "trace": downstream.get("trace")})
    return command


async def enqueue_portal_turn(
    conn: Any, message: NormalizedMessage, row_id: int, *, store: Any, tag_id: str | None = None,
) -> None:
    """The turn a portal message is owed, in the line's transaction: no bridge event, no stream,
    the room its sender's."""
    await store.enqueue_work(
        conn, event_id=None, kind="turn", ordinal=1, platform=PORTAL, account_key=PORTAL,
        conversation_id=message.conversation_id,
        payload=turn_payload(tag_id=tag_id or uuid.uuid4().hex[:12], message=message,
                             row_id=row_id, decision=PORTAL_DECISION, occasion="tag"),
    )
