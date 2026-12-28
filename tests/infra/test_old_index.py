"""The words of a message or a post that is taken away leave the old index with it."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import MESSAGES
from tests.infra.test_item_registration import _PERSON, _registration, _Writer
from tests.infra.test_item_registration import engine as engine

SHA = "ab" * 32


@pytest.mark.parametrize("gone", ["memory_node", "memory_edge"])
async def test_a_message_is_hidden_even_when_the_index_cannot_drop_it(engine, caplog, gone):
    """A deploy may have dropped the tables while this process still serves."""
    writer = _Writer(engine, _registration())
    store = SqlRecordStore(engine, registration=writer.registration)
    hidden = await store.append(message=writer._message(), person_id=_PERSON)
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"DROP TABLE {gone}"))
    assert await store.hide_message(message_id=hidden, now_ms=9000)
    async with engine.begin() as conn:
        held = sa.select(MESSAGES.c.hidden_at).where(MESSAGES.c.id == hidden)
        assert await conn.scalar(held) == 9000
        assert await tombstone_items(conn, MESSAGES, MESSAGES.c.id == hidden)
        assert await conn.scalar(held) is None
    assert "the old index keeps the words" in caplog.text
