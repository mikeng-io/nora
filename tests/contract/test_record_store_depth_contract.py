"""Shared SQL and fake `RecordStore.depth_to` behavior: the window `recent` needs to reach a
quoted row, at the instant `recent` reads."""

# ruff: noqa: F811 - pytest resolves the imported fixture names.
from __future__ import annotations

import sqlalchemy as sa

from nora.infra.sql.record_store import SqlRecordStore
from tests.contract.test_record_store_contract import (  # noqa: F401 - fixtures used by name
    _msg,
    _record_db,
    store,
)
from tests.fixtures.receipt import received_when_sent


async def _received_when_sent(store) -> bool:
    """Align SQL receipt with send time; the fake has no receipt time. True for SQL."""
    if not isinstance(store, SqlRecordStore):
        return False
    async with store._engine.begin() as conn:
        await received_when_sent(conn)
    return True


async def test_quote_depth_uses_the_same_visible_rows_as_recent(store):
    parent = await store.append(message=_msg(ts=1))
    removed = await store.append(message=_msg(ts=2))
    await store.append(message=_msg(ts=3))
    assert await store.hide_message(message_id=removed, now_ms=4)
    depth = await store.depth_to(conversation_id="g1", ts=1)
    assert depth == 2
    assert [row.ts for row in await store.recent(conversation_id="g1", limit=depth)] == [1, 3]
    assert await store.hide_message(message_id=parent, now_ms=5)
    for ts in (1, 999):
        assert await store.depth_to(conversation_id="g1", ts=ts) is None


async def test_depth_to_is_scoped_to_the_conversation(store):
    await store.append(message=_msg(conv="g1", ts=1))
    await store.append(message=_msg(conv="g2", ts=5))
    assert await store.depth_to(conversation_id="g1", ts=5) is None


async def test_depth_to_on_a_duplicated_ts_matches_recents_own_tie_break(store):
    """Depth includes the full timestamp tie, and an as-of bound keeps the tie it ends on."""
    await store.append(message=_msg(body="older", ts=5))
    await store.append(message=_msg(body="newer-same-ts", ts=5))
    await store.append(message=_msg(body="after", ts=6))
    assert await store.depth_to(conversation_id="g1", ts=5) == 3
    await _received_when_sent(store)
    assert await store.depth_to(conversation_id="g1", ts=5, as_of_ms=5) == 2


async def test_depth_to_counts_only_the_rows_recent_returns_at_the_same_instant(store):
    """A row sent before the cutoff but received after it is in neither read."""
    await store.append(message=_msg(body="parent", ts=5))
    await store.append(message=_msg(body="late", ts=6))
    await store.append(message=_msg(body="trigger", ts=7))
    if await _received_when_sent(store):
        async with store._engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE messages SET created_at = to_timestamp(0.008)::text WHERE ts = 6"))
    rows = await store.recent(conversation_id="g1", limit=9, as_of_ms=7)
    expected = ["parent", "trigger"] if isinstance(store, SqlRecordStore) else [
        "parent", "late", "trigger"]
    assert [row.body for row in rows] == expected
    assert await store.depth_to(conversation_id="g1", ts=5, as_of_ms=7) == len(expected)
