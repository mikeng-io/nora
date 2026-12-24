"""Work an earlier version saved and stopped before finishing, run by this version's queue.

The payloads are what v7.21.54's own code writes, kept literal so a rename here cannot follow
them.
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.schema import BRIDGE_WORK
from tests.integration.harness import ScriptedTurn
from tests.integration.test_bridge_queue_edits import (
    ACCOUNT,
    CONV,
    PLATFORM,
    _envelope,
    _register_event,
    _runner,
    _work_rows,
)
from tests.integration.test_bridge_queue_edits import bridge as bridge

pytestmark = pytest.mark.integration

_MESSAGE: dict[str, Any] = {
    "platform": "signal", "conversation_id": "g-bridge", "conversation_type": "group",
    "sender_id": "+00000000002", "sender_name": "Sender", "timestamp": 1000,
    "body": "nora say something", "raw": {"dataMessage": {"message": "nora say something"}},
    "mentions": [], "quote": None, "media": [], "message_id": "m1000", "media_blobs": [],
    "external_files": [], "voice": False, "thread": "", "edit_of": None, "touch": None,
}
_DECISION = {
    "engage": True, "reason": "mention", "rationale": None, "confidence": None,
    "threshold": None, "allow_episode": False, "relevance_gate": False,
}
_TURN = {
    "tag_id": "fe60fb74b836", "stream": "generated-stream", "stream_id": "1-0",
    "message": _MESSAGE, "decision": _DECISION, "occasion": "tag", "admission": None,
    "trace": None, "enqueued_ms": 1005,
}
_HANDOFF = {
    "message": _MESSAGE, "row_id": 1,
    "person": {
        "person_id": "sender", "name": "Sender", "honcho_peer_id": "sender",
        "first_name": "", "last_name": "", "aliases": [],
    },
    "absorbed": True, "decision": _DECISION, "unit": None,
}


async def test_a_turn_saved_before_the_upgrade_is_answered(bridge, harness_factory):
    h = await harness_factory(script=[ScriptedTurn(
        tool_calls=[("message_send", {"text": "late reply"})], final_text="late reply")])
    store, redis, _ = bridge
    async with store._engine.begin() as conn:
        await conn.execute(sa.insert(BRIDGE_WORK).values(
            kind="turn", ordinal=1, platform=PLATFORM, account_key=ACCOUNT,
            conversation_id=CONV, payload=_TURN,
        ))
    turn = await store.claim_next(owner="w-test", lease_seconds=60)
    await _runner(store, redis, h)._execute(turn)
    await h.drain()
    [row] = await _work_rows(store, kind="turn")
    assert (row["state"], h.sink.texts) == ("done", ["late reply"])


async def test_an_ingest_recorded_before_the_upgrade_still_owes_its_turn(bridge, harness):
    """The stop fell between the recorded message and its turn."""
    store, redis, stream = bridge
    env = _envelope("nora say something", 1000)
    await _register_event(store, redis, stream, env)
    async with store._engine.begin() as conn:
        await store.patch_event(conn, env.event_id, {"message_row_id": 1, "handoff": _HANDOFF})
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    await _runner(store, redis, harness)._execute(work)
    [ingest] = await _work_rows(store, kind="ingest")
    [turn] = await _work_rows(store, kind="turn")
    assert (ingest["state"], turn["state"]) == ("done", "pending")
