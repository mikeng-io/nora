"""A message or a post that is taken away leaves the old index, with who said it and where."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MEMORY_EDGE, MEMORY_NODE, MESSAGES, SOCIAL_ITEM
from tests.infra.test_item_registration import _PERSON, _registration, _Writer
from tests.infra.test_item_registration import engine as engine

SHA = "ab" * 32


async def _index(conn, source: str, media: str, key: str) -> None:
    """The source and another beside it, each with a picture, a person and a place of its own."""
    for held in (key, f"{key}9"):
        picture, person, venue = f"{held}:{SHA}", f"person of {held}", f"place of {held}"
        for kind, node in ((source, held), (media, picture), ("person", person),
                           ("place", venue), ("place", f"district of {held}")):
            await conn.execute(sa.insert(MEMORY_NODE).values(
                kind=kind, source_id=node, unit="generated-unit", text="generated words"))
        for kind, node, rel, end_kind, end in (
            (media, picture, "attached_to", source, held), (media, picture, "in_room", "room", "r"),
            (source, held, "in_room", "room", "r"), (source, held, "authored_by", "person", person),
            (source, held, "located_in", "place", venue),
            ("place", venue, "located_in", "place", f"district of {held}"),
        ):
            await conn.execute(sa.insert(MEMORY_EDGE).values(
                src_kind=kind, src_id=node, rel=rel, dst_kind=end_kind, dst_id=end,
                provenance="generated"))
    await conn.execute(sa.insert(MEMORY_NODE).values(kind="room", source_id="r"))


async def _only_the_other_is_left(engine, key: str) -> bool:
    other = f"{key}9"
    nodes = {other, f"{other}:{SHA}", f"person of {other}", f"place of {other}",
             f"district of {other}", "r"}
    async with engine.connect() as conn:
        assert set(await conn.scalars(sa.select(MEMORY_NODE.c.source_id))) == nodes
        owners = set(await conn.scalars(sa.select(MEMORY_EDGE.c.src_id)))
    return owners == {other, f"{other}:{SHA}", f"place of {other}"}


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
    assert await _only_the_other_is_left(engine, str(key))


async def test_a_post_that_expires_leaves_the_old_index_with_its_pictures(engine):
    writer = _Writer(engine, _registration())
    await writer.write("social_item")
    async with engine.begin() as conn:
        network, item = (await conn.execute(
            sa.select(SOCIAL_ITEM.c.network, SOCIAL_ITEM.c.item_id))).one()
        await _index(conn, "social", "social_media", f"{network}:{item}")
        await tombstone_items(conn, SOCIAL_ITEM)
    assert await _only_the_other_is_left(engine, f"{network}:{item}")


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
