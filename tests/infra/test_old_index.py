"""The words of a message or a post that is taken away leave the old index with it."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import MEMORY_EDGE, MEMORY_NODE, MESSAGES, SOCIAL_ITEM
from tests.infra.test_item_registration import _PERSON, _registration, _Writer
from tests.infra.test_item_registration import engine as engine

SHA = "ab" * 32


async def _index(conn, source: str, media: str, key: str) -> None:
    for kind, node in ((source, key), (media, f"{key}:{SHA}"), (source, f"{key}9"),
                       (media, f"{key}9:{SHA}")):
        await conn.execute(sa.insert(MEMORY_NODE).values(
            kind=kind, source_id=node, unit="generated-unit", text="generated words"))
    for node in (key, f"{key}9"):
        await conn.execute(sa.insert(MEMORY_EDGE).values(
            src_kind=media, src_id=f"{node}:{SHA}", rel="attached_to", dst_kind=source,
            dst_id=node, provenance="generated"))


async def _left(engine) -> set[str]:
    async with engine.connect() as conn:
        return set(await conn.scalars(sa.select(MEMORY_NODE.c.source_id)))


@pytest.mark.parametrize("way", ["hidden", "removed"])
async def test_a_message_taken_away_leaves_the_old_index_with_its_pictures(engine, way):
    writer = _Writer(engine, _registration())
    store = SqlRecordStore(engine, registration=writer.registration)
    key = await store.append(message=writer._message(), person_id=_PERSON)
    async with engine.begin() as conn:
        await _index(conn, "message", "media", str(key))
    if way == "hidden":
        assert await store.hide_message(message_id=key, now_ms=9000)
    else:
        async with engine.begin() as conn:
            assert await tombstone_items(conn, MESSAGES, MESSAGES.c.id == key)
    assert await _left(engine) == {f"{key}9", f"{key}9:{SHA}"}


async def test_a_post_that_expires_leaves_the_old_index_with_its_pictures(engine):
    writer = _Writer(engine, _registration())
    await writer.write("social_item")
    async with engine.begin() as conn:
        network, item = (await conn.execute(
            sa.select(SOCIAL_ITEM.c.network, SOCIAL_ITEM.c.item_id))).one()
        await _index(conn, "social", "social_media", f"{network}:{item}")
        await tombstone_items(conn, SOCIAL_ITEM)
    assert await _left(engine) == {f"{network}:{item}9", f"{network}:{item}9:{SHA}"}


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
