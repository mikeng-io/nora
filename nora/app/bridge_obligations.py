"""Enqueue the turn for an admitted tag or verified room command."""

from __future__ import annotations

import uuid
from typing import Any

from nora.app.bridge_payloads import _decision_dict
from nora.platform.bridge.rehydrate import message_to_dict


async def enqueue_downstream(
    conn: Any, *, store: Any, work: Any, envelope: Any, message: Any,
    decision: Any, row_id: Any, room_command: Any,
    downstream: dict[str, Any],
) -> bool:
    """Return whether the enqueued turn was a room command."""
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
                "tag_id": tag_id,
                "stream": work.payload.get("stream"),
                "stream_id": work.payload.get("stream_id"),
                "message": message_to_dict(message),
                "message_row_id": row_id,
                "decision": _decision_dict(decision),
                # The explicit-command occasion survives durable rehydration.
                "occasion": "room_command" if command else "tag",
                "admission": None,
                **downstream,
            })
    return command
