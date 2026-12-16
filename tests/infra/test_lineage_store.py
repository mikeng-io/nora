"""Lineage on the derived stores, against Postgres (migration `0073_lineage`).

Two halves. The BACKFILL: rows written before lineage existed get it from their
own citations, and origin-room-only lineage where a citation cannot be
resolved. The WRITERS: every new note, Standing and culture row gets the same
rule from its store, so the column is never left to a default a reader would
have to guess about.

Fixtures are generated: room ids, person ids and bodies are placeholders.
"""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from nora.domain.lineage import (
    BODY,
    ROW,
    UNRESOLVED,
    WORKING_SET,
    Lineage,
    LineageEntry,
    message,
    unresolved,
)
from nora.domain.standing import Standing, WorkingSetItem
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.notes import SqlNoteStore
from nora.infra.sql.standing import SqlStandingStore

ROOM_A = "room-a"
ROOM_B = "room-b"


KEY_A, KEY_B, KEY_C = "signal:room-a", "signal:room-b", "signal:room-c"


@pytest.fixture
async def engine(clean_pg_url):
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _message(engine, *, room: str, ts: int) -> int:
    async with engine.begin() as conn:
        return (await conn.execute(sa.text(
            "INSERT INTO messages (platform, conversation_id, conversation_type, "
            "sender_id, ts, body) VALUES ('signal', :room, 'group', 's', :ts, 'x') "
            "RETURNING id"
        ), {"room": room, "ts": ts})).scalar_one()


async def test_a_new_note_rests_on_its_room_and_every_room_it_cites(engine):
    await _message(engine, room=ROOM_A, ts=3_000)
    in_b = await _message(engine, room=ROOM_B, ts=4_000)
    store = SqlNoteStore(engine)
    note = await store.create(
        unit="unit-1", title="a plan", description="d", uncertainty="u",
        closing_condition="c", established_in=ROOM_A, body=f"- a plan [{in_b}]",
        established_by="tag:p1", now_ms=9_000, anchor_date=20260929,
    )
    read = await store.read(unit="unit-1", note_id=note.id)
    assert read is not None
    head, _rev = read
    assert set(head.lineage.section(ROW)) == {message(KEY_A), message(KEY_B)}
    async with engine.connect() as conn:
        as_of = (await conn.execute(sa.text(
            "SELECT as_of FROM note WHERE id = :id"), {"id": note.id})).scalar_one()
    assert as_of == 4_000


async def test_a_revision_from_another_room_widens_the_note_and_an_uncited_one_is_unresolved(
    engine,
):
    await _message(engine, room=ROOM_A, ts=500)   # room A's Record names its platform
    store = SqlNoteStore(engine)
    note = await store.create(
        unit="unit-1", title="a plan", description="d", uncertainty="u",
        closing_condition="c", established_in=ROOM_A, body="legacy",
        established_by="tag:p1", now_ms=1_000, anchor_date=20260929,
    )
    rev = await store.append_revision(
        unit="unit-1", note_id=note.id, body="legacy again",
        parent_revision_id=note.head_revision_id, established_by="tag:p2",
        now_ms=2_000, evidence_room=KEY_C,
    )
    head, _ = await store.read(unit="unit-1", note_id=note.id)  # type: ignore[misc]
    assert set(head.lineage.section(ROW)) == {message(KEY_A), message(KEY_C)}
    await store.append_revision(
        unit="unit-1", note_id=note.id, body="no room, no citation",
        parent_revision_id=rev.id, established_by="dreamer:x", now_ms=3_000,
    )
    head, _ = await store.read(unit="unit-1", note_id=note.id)  # type: ignore[misc]
    assert set(head.lineage.section(ROW)) == {
        message(KEY_A), message(KEY_C), unresolved(KEY_A),
    }


async def test_standing_writes_rest_on_its_own_room(engine):
    last = await _message(engine, room=ROOM_A, ts=6_000)
    standing_store = SqlStandingStore(engine)
    await standing_store.write(standing=Standing(
        platform="signal", conversation_id=ROOM_A, body="a position",
        fold_count=1, updated_at=8_000, last_folded_row_id=last,
        working_set=(WorkingSetItem(what="an option", source="web_search", found_at=8_000),),
    ))
    held = await standing_store.read(platform="signal", conversation_id=ROOM_A)
    assert held is not None
    own = {message(KEY_A), unresolved(KEY_A)}
    assert set(held.lineage.section(BODY)) == own
    assert set(held.lineage.section(WORKING_SET)) == own
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.text(
            "SELECT as_of, lineage FROM standing UNION ALL "
            "SELECT as_of, lineage FROM standing_revision"))).all()
    assert [r.as_of for r in rows] == [6_000, 6_000]
    assert rows[0].lineage == rows[1].lineage


def test_lineage_json_round_trips_and_a_malformed_entry_reads_as_unresolved():
    good = Lineage.of({ROW: [message(KEY_B), message(KEY_A)]})
    assert good.to_json() == [["message", None, KEY_A], ["message", None, KEY_B]]
    assert Lineage.from_json(json.loads(json.dumps(good.to_json()))) == good
    bad = Lineage.from_json([[3, None, None], "nonsense"], origin=ROOM_A)
    assert set(bad.section(ROW)) == {LineageEntry(kind=UNRESOLVED, origin=ROOM_A)}
    assert Lineage.from_json(None).sections == ()



async def test_a_room_with_nothing_on_record_gets_only_unresolved(engine):
    """A note whose own room has no message on record has
    no platform to key it by: it rests on `unresolved` at the bare id, shown
    only there, never on a `message` entry naming a room it cannot key."""
    store = SqlNoteStore(engine)
    note = await store.create(
        unit="unit-1", title="quiet", description="d", uncertainty="u",
        closing_condition="c", established_in="room-silent", body="legacy",
        established_by="tag:p1", now_ms=1_000, anchor_date=20260929,
    )
    head, _ = await store.read(unit="unit-1", note_id=note.id)  # type: ignore[misc]
    assert set(head.lineage.section(ROW)) == {unresolved("room-silent")}
