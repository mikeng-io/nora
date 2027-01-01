"""What people typed in a room is marked as it arrives, and only that is told across the rooms of a
unit: through the platform's own parser, the record, the talk it is in and the search."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from discord import MessageType

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, LiveRoom, message, said
from nora.domain.models import DeliveryStatus
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_EXCHANGE, GRAPH_SEARCH
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import EMBEDDING_DIMENSIONS, MESSAGES
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.adapters import query_engine_search
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_matches import exchange_rows
from nora.memory.adapters.query_engine_ranges import about_items
from nora.memory.adapters.query_engine_search import lexical_ids, vector_ids
from nora.memory.adapters.query_engine_told import lineage_now
from nora.memory.domain.query_engine import SeedWindow
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.memory.wire import graph_query_engine
from nora.platform.discord.parser import parse_discord_edit, parse_discord_message
from nora.policy import Conversation, Policy
from tests.infra.test_document_sources_migration import _connect
from tests.infra.test_retrieval_scope import AT, BOUNDS, OTHER, OTHER_ROOM, PERSON, UNIT, references
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_search_by_words_untold import _forget as forget
from tests.infra.test_what_a_note_repeats import WIDER, tell_across_rooms
from tests.infra.test_what_a_note_repeats import unit as unit
from tests.test_discord_parser import OWN_ID, FakeAttachment, FakeUser, _message

#: The room on Discord that Carl is not in, and the readers of it.
SOURCE = "1/2"
THERE = ReadingRoom("discord", SOURCE, LiveRoom(frozenset({PERSON, OTHER})))
PICTURE = {"attachments": [FakeAttachment(17, "image/png")]}
FILE = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit"


class Room:
    """Ben and Ana's room on Discord, written to as the bridge writes."""

    def __init__(self, unit: Any) -> None:
        self.unit = unit
        rooms = (*unit.policy.rooms(), Conversation(
            "discord", frozenset({SOURCE}), frozenset({PERSON, OTHER}), primary_id=SOURCE,
            unit=UNIT))
        unit.policy = Policy(rooms, _by_id={(one.platform, one.primary_id): one for one in rooms})
        self.store = SqlRecordStore(unit.engine, registration=SqlItemRegistration(
            RegistrationScope(unit.policy, unit.persons),
            RuntimeRevisions({}, unit.policy, unit.persons)))

    async def says(self, *, minute: int = 0, hers: bool = False, voice: bool = False,
                   **fields: Any) -> int:
        parsed = parse_discord_message(_message(**fields), own_id=OWN_ID)
        assert parsed is not None
        at = AT + timedelta(minutes=minute)
        return await self.store.append(
            message=replace(parsed, timestamp=int(at.timestamp() * 1000), voice=voice),
            is_nora=hers, person_id=None if hers else PERSON,
            delivery_status=DeliveryStatus.SENT)

    async def corrects(self, row: int, *, minute: int, **fields: Any) -> None:
        changed = _message(**fields)
        changed.edited_at = AT + timedelta(minutes=minute)
        parsed = parse_discord_edit(changed, own_id=OWN_ID)
        assert parsed is not None
        await self.store.append_edit(message_id=row, message=parsed)

    async def shown(self, row: int, reader: ReadingRoom = WIDER) -> dict[str, str]:
        """What `reader` is given of a message, and of the one talk there is in the room."""
        async with self.unit.engine.connect() as conn:
            line = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == row))
            x = GRAPH_EXCHANGE.c
            [talk] = (await conn.scalars(sa.select(x.graph_id).where(
                x.conversation_id == SOURCE, x.state == "live"))).all()
        found = {}
        for name, key in (("message", line), ("talk", talk)):
            result = await self.unit.service().retrieve(
                reader, references(key), replace(BOUNDS, depth=0))
            assert result.status != "unavailable", result.cause
            found |= dict.fromkeys(
                (name for one in result.rows if one.graph_id == key), str(result.rows))
        return found


@pytest.mark.parametrize(("line", "told"), [
    ({"content": "The invented cedar meeting is at two"}, True),
    ({"content": "", "poll": object()}, False),
    ({"content": "Which day?", "poll": object()}, False),
    ({"content": "", "message_snapshots": [object()]}, False),
    ({"content": "", "embeds": [object()]}, False),
    ({"content": "Ana joined", "type": MessageType.new_member}, False),
    ({"content": "I count your steps", "author": FakeUser(43, bot=True)}, False),
    ({"content": "", **PICTURE}, False),
    ({"content": "Our cedar draft", **PICTURE}, False),
    ({"content": f"The cedar plan: {FILE}"}, False),
    ({"content": "Heard in the voice channel", "voice": True}, False),
    ({"content": "Ana is at the harbour", "hers": True}, False),
], ids=["typed", "a poll", "a poll with a text", "a forward", "an embed", "a line of Discord's",
        "a bot's", "a picture", "a caption", "a link to a file", "heard", "Nora's"])
async def test_a_message_is_told_if_a_person_typed_it_and_a_talk_if_all_of_it_is(unit, line, told):
    room = Room(unit)
    typed = await room.says(content="The lantern costs ninety")
    other = await room.says(minute=1, **line)
    assert not await room.shown(typed) and not await room.shown(other)
    assert set(await room.shown(other, THERE)) == {"message", "talk"}
    tell_across_rooms(unit)
    assert set(await room.shown(typed)) == {"message", *(("talk",) if told else ())}
    assert set(await room.shown(other)) == ({"message", "talk"} if told else set())
    async with unit.engine.connect() as conn:  # Whom or what a talk only names has no source.
        assert set(await conn.scalars(sa.select(sa.cast(EDGE.c.lineage, sa.Text)).where(
            EDGE.c.writer == "SqlExchanges"))) == {"{}"}


async def test_a_corrected_message_is_told_as_it_reads_now(unit):
    room = Room(unit)
    row = await room.says(content="The cedar meeting is at two")
    await room.corrects(row, minute=1, content="The cedar meeting is at three")
    tell_across_rooms(unit)
    shown = await room.shown(row)
    assert set(shown) == {"message", "talk"} and all("three" in one for one in shown.values())


@pytest.mark.parametrize("added", [
    {"content": "The cedar draft", **PICTURE}, {"content": f"The cedar plan: {FILE}"},
], ids=["a picture", "a link to a file"])
async def test_a_file_added_to_a_message_closes_it_and_its_talk(unit, added):
    room = Room(unit)
    row = await room.says(content="The cedar draft")
    tell_across_rooms(unit)
    assert set(await room.shown(row)) == {"message", "talk"}
    await room.corrects(row, minute=1, **added)
    assert not await room.shown(row) and set(await room.shown(row, THERE)) == {"message", "talk"}
    await room.corrects(row, minute=2, content="The cedar draft is off")
    assert set(await room.shown(row)) == {"message", "talk"}


async def test_no_later_wording_makes_words_of_what_was_none(unit):
    """A caption that is corrected can come without its picture; so can what was said before."""
    room = Room(unit)
    row = await room.says(content="The cedar draft", **PICTURE)
    await room.corrects(row, minute=1, content="The final cedar draft")
    tell_across_rooms(unit)
    assert not await room.shown(row)


BUDGET = GraphReadBudget(anchors=8, candidates=8, edges=8, rows=8, seconds=10)


@asynccontextmanager
async def _reading(unit: Any, time: GraphReadTime) -> AsyncIterator[Any]:
    access = IdentityAccess.for_files(unit.persons, unit.policy)
    async with graph_query_engine(
        unit.engine, access, LineagePolicy.from_policy(unit.policy, access=access),
    ).open_audience(WIDER, frozenset(), time, BUDGET) as read:
        yield read


@pytest.fixture
async def notes_there(unit):
    """In the room Carl is not in: a note of what people typed, under four newer closed ones."""
    where, vector = f"signal:{OTHER_ROOM}", [1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1)
    for n, name in enumerate(("open", "one", "two", "three", "four")):
        at = AT + timedelta(minutes=n)
        await unit.claim(name, content={"text": "The cedar lantern costs ninety"},
                         exposure="external", origin_room=where, asserted_at=at, occurred_at=at,
                         lineage=Lineage.of({ROW: [(message if n else said)(where)]}).to_json())
    async with unit.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name == "claim").values(
                embedding=vector, embedding_model="fixture"))
    tell_across_rooms(unit)
    return vector


@pytest.mark.parametrize("by", ["words", "meaning"])
async def test_a_closed_row_of_another_room_takes_no_place_in_a_search(
        unit, notes_there, monkeypatch, by):
    for limit in ("LEXICAL_SCOPE_ROWS", "EXACT_VECTOR_SCOPE_ROWS", "OUTSIDE_SEED_KEYS"):
        monkeypatch.setattr(query_engine_search, limit, 2)
    for window in (None, SeedWindow(AT - timedelta(days=9), AT - timedelta(days=8))):
        time = GraphReadTime(datetime.now(UTC), seed_window=window)
        async with _reading(unit, time) as read:
            scope = read._audience.scope
            found = await (
                lexical_ids(read._conn, UNIT, time, scope, "cedar lantern") if by == "words" else
                vector_ids(read._conn, UNIT, time, scope, "fixture", notes_there, 8))
        # Outside the window that is searched, it says that there is one, and no more.
        assert (found.ids if window is None else found.outside.ids) == ("open",)
        assert not found.exceeded and not found.outside.overflow


async def test_a_search_of_very_many_rows_leaves_the_closed_ones_out_too(
        unit, notes_there, monkeypatch):
    """Where there are too many to compare each, the index of vectors is asked."""
    monkeypatch.setattr(query_engine_search, "EXACT_VECTOR_SCOPE_ROWS", 0)
    time = GraphReadTime(datetime.now(UTC))
    async with _reading(unit, time) as read:
        found = await vector_ids(
            read._conn, UNIT, time, read._audience.scope, "fixture", notes_there, 8)
    assert found.exceeded and found.ids == ("open",)


async def test_a_closed_message_of_another_room_takes_no_place_in_a_search(unit, monkeypatch):
    room = Room(unit)
    row = await room.says(content="The cedar lantern costs ninety")
    for minute in range(1, 5):
        await room.says(minute=minute, content="The cedar lantern", **PICTURE)
    monkeypatch.setitem(find.__kwdefaults__, "within", 2)
    tell_across_rooms(unit)
    now = datetime.now(UTC)
    found = await unit.service().search(
        WIDER, RetrievalAnchors(kind="message", exact_terms=("cedar",)),
        replace(BOUNDS, until=now), concerns=frozenset(), as_of=None, already_shown=frozenset(),
        now=now)
    assert (found.status, found.match_count) == ("ok", 1), found
    assert "ninety" in str(found.rows[0].content) and await room.shown(row)


async def test_a_closed_talk_of_another_room_takes_no_place_among_the_talks_with_a_word(
        unit, monkeypatch):
    room = Room(unit)
    await room.says(content="The cedar lantern costs ninety")
    for day in range(1, 5):  # What is typed in it may be told; the talk with its picture may not.
        await room.says(minute=day * 1440, content="The cedar lantern")
        await room.says(minute=day * 1440 + 1, content="", **PICTURE)
    monkeypatch.setitem(find.__kwdefaults__, "within", 2)
    tell_across_rooms(unit)
    now = datetime.now(UTC)
    found = await unit.service().search(
        WIDER, RetrievalAnchors(kind="exchange", exact_terms=("cedar",)),
        replace(BOUNDS, until=now), concerns=frozenset(), as_of=None, already_shown=frozenset(),
        now=now)
    assert (found.status, found.match_count) == ("ok", 1), found
    assert "ninety" in str(found.rows[0].content)


@pytest.mark.parametrize("gone", [False, True])
async def test_the_line_of_an_item_that_may_be_told_leads_to_it_until_it_is_taken_back(unit, gone):
    """Code writes the line with the item or the talk, and it names no source of its own."""
    room, e = Room(unit), EDGE.c
    row = await room.says(content="The cedar lantern costs ninety")
    await room.says(minute=1440, content="The cedar lantern", **PICTURE)  # It is not told.
    async with unit.engine.connect() as conn:
        line = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == row))
        about, where = (await conn.execute(sa.select(e.id, e.dst_id).where(
            e.src_id == line, e.dst_id.contains(":room:")))).one()
        cites, talk = (await conn.execute(sa.select(e.id, e.src_id).where(
            e.dst_id == line, e.type == "cites"))).one()
    for one in (about, cites) if gone else ():
        await forget(unit, one)
    tell_across_rooms(unit)
    now = datetime.now(UTC)
    async with _reading(unit, GraphReadTime(now)) as read:
        came = await find(read, about_items(
            read, {where: None}, AT - timedelta(days=1), now), None)
        talks = await exchange_rows(read, (line,))
    assert [row.graph_id for _, row in came.complete()] == ([] if gone else [line])
    assert {key: row.graph_id for key, row in talks.items()} == ({} if gone else {line: talk})
    assert read.left_out is None


async def test_a_limit_that_a_message_has_already_is_kept_by_it_and_its_talk(unit):
    room = Room(unit)
    row = await room.says(content="The cedar draft")
    limit = Lineage.of({ROW: [LineageEntry(PRESENCE, PERSON)]}).to_json()
    async with unit.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row).values(lineage=limit))
        await SqlExchanges().rebuild_exchanges(conn)
        assert await conn.scalar(sa.select(lineage_now()).where(MESSAGES.c.id == row)) == limit
        assert (await conn.scalars(sa.select(GRAPH_EXCHANGE.c.lineage).where(
            GRAPH_EXCHANGE.c.conversation_id == SOURCE))).all() == [limit]
    tell_across_rooms(unit)
    assert not await room.shown(row)


async def test_a_past_moment_is_told_by_the_wording_it_had(unit):
    room = Room(unit)
    row = await room.says(content="The cedar draft")
    await room.corrects(row, minute=2, content="The cedar draft", **PICTURE)
    await room.corrects(row, minute=4, content="The cedar draft is off")
    tell_across_rooms(unit)
    async with unit.engine.connect() as conn:
        for minute, words in ((1, True), (3, False), (5, True), (None, True)):
            clock = None if minute is None else AT + timedelta(minutes=minute)
            lineage = await conn.scalar(sa.select(lineage_now(clock)).where(MESSAGES.c.id == row))
            assert lineage == ([said(f"discord:{SOURCE}").to_json()] if words else {}), minute


@pytest.mark.parametrize("held", ["unit", "messages", "message_edit"])
def test_the_migration_waits_for_no_reader_and_marks_nothing_from_before(empty_pg_url, held):
    config = alembic_config(empty_pg_url)
    command.upgrade(config, "0250_access_reader_statements")
    engine = _connect(empty_pg_url)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, ts,"
                " body) VALUES ('signal', 'games', 'group', 'invented', 1, 'at ten')"))
            conn.execute(sa.text(
                "INSERT INTO message_edit (message_id, ts, body) SELECT id, 2, body FROM messages"))
            files = sa.text("SELECT pg_relation_filenode('unit'), pg_relation_filenode('messages'),"
                            " pg_relation_filenode('message_edit')")
            before = conn.execute(files).one()
        with engine.begin() as reader:
            reader.execute(sa.text(f"SELECT 1 FROM {held}"))  # noqa: S608
            with pytest.raises(sa.exc.DBAPIError, match="lock timeout"):
                command.upgrade(config, "0251_unit_tells_across_rooms")
        command.upgrade(config, "0251_unit_tells_across_rooms")
        with engine.connect() as conn:
            assert conn.execute(files).one() == before  # No table was written anew.
            assert conn.execute(sa.text(
                "SELECT m.typed_words, e.typed_words FROM messages m, message_edit e")).one() == (
                    False, False)
        command.downgrade(config, "0250_access_reader_statements")
    finally:
        engine.dispose()
