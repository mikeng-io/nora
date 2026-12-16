"""The Notebook's projection into the memory index: explicit projection
doubles seed every note, memo, lesson, event and culture or Character entry's
node and edges at the scope the projector reads them by.

Module-scoped database per `test_memory_projection_record.py`'s pattern (one
migrated database, truncated between tests)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import psycopg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.models import NormalizedMessage
from nora.domain.note_body import citations_in
from nora.domain.notes import Note, NoteSupersedeReason
from nora.infra.sql import memory_index
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import (
    MEMORY_EDGE,
    MEMORY_NODE,
    MEMORY_PROJECTION_QUEUE,
    NOTE,
    NOTE_REVISION,
)
from tests.fixtures.legacy_projection import (
    ProjectingLessonStore,
    ProjectingNoteStore,
    ProjectingRecordStore,
)

pytestmark = pytest.mark.asyncio

_ROOM = "signal:g1"
_UNIT = "unit-a"


@pytest.fixture(scope="module")
def _db(pg_admin: Any) -> Iterator[str]:
    dbname = "t_memory_notebook_" + uuid4().hex
    with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    url = (
        f"postgresql+asyncpg://{pg_admin.user}:{pg_admin.password}"
        f"@{pg_admin.host}:{pg_admin.port}/{dbname}"
    )
    run_migrations(url)
    try:
        yield url
    finally:
        with psycopg.connect(
            pg_admin.dsn(pg_admin.maintenance_db), autocommit=True
        ) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (dbname,),
            )
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}"')


@pytest.fixture
async def engine(_db: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(_db)
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            for table in (
                "messages", "note", "note_revision", "memo", "memo_revision", "lesson",
                "lesson_revision", "events", "event_revision", "event_rsvps", "culture",
                "culture_revision", "reminders", "row_history", "memory_node",
                "memory_edge", "memory_projection_queue",
            ):
                await conn.execute(sa.text(f'TRUNCATE "{table}" CASCADE'))
        await eng.dispose()


async def _said(engine: Any, body: str = "dinner on friday?") -> str:
    """A message in the room, so the Record can name `g1`'s room key."""
    mid = await ProjectingRecordStore(engine).append(
        message=NormalizedMessage(
            "signal", "g1", "group", "+10000000001", "Member A", 1000, body, {},
        ),
        person_id="member-a",
    )
    return str(mid)


async def _nodes(engine: Any) -> dict[tuple[str, str], Any]:
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(MEMORY_NODE))).all()
    return {(r.kind, r.source_id): r for r in rows}


async def _edges(engine: Any, kind: str, sid: str) -> set[tuple[str, str, str, str, str]]:
    """Every edge into or out of `(kind, sid)`."""
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            MEMORY_EDGE.c.src_kind, MEMORY_EDGE.c.src_id, MEMORY_EDGE.c.rel,
            MEMORY_EDGE.c.dst_kind, MEMORY_EDGE.c.dst_id,
        ).where(sa.or_(
            sa.and_(MEMORY_EDGE.c.src_kind == kind, MEMORY_EDGE.c.src_id == sid),
            sa.and_(MEMORY_EDGE.c.dst_kind == kind, MEMORY_EDGE.c.dst_id == sid),
        )))).all()
    return {tuple(r) for r in rows}


async def _citations(engine: Any, revision_id: str) -> list[str]:
    async with engine.connect() as conn:
        return list((await conn.execute(
            sa.select(NOTE_REVISION.c.citations).where(NOTE_REVISION.c.id == revision_id)
        )).scalar_one())


async def _note(store: ProjectingNoteStore, title: str, body: str, now_ms: int = 10) -> Note:
    return await store.create(
        unit=_UNIT, title=title, description="an open question",
        uncertainty="not settled", closing_condition="someone confirms",
        established_in="g1", body=body, established_by="tag:member-a", now_ms=now_ms,
        anchor_date=20261020, anchor_entity_ids=("Member B",),
    )


async def test_a_note_is_projected_through_its_revisions_and_retirement(engine):
    await _said(engine)
    store = ProjectingNoteStore(engine)
    note = await _note(store, "Friday dinner", "- where to eat [1]")
    event_id = str(uuid4())
    async with engine.begin() as conn:
        await conn.execute(sa.update(NOTE).where(NOTE.c.id == note.id).values(
            event_id=event_id, exclude_persons=["member-c"],
        ))

    node = (await _nodes(engine))[("note", note.id)]
    assert (node.unit, node.origin_room, node.persons, node.state) == (
        _UNIT, None, [], "live",
    )
    assert node.text == "Friday dinner\n- where to eat [1]"

    revision = await store.append_revision(
        unit=_UNIT, note_id=note.id, body="- the noodle place [1]",
        parent_revision_id=note.head_revision_id, established_by="tag:member-a",
        now_ms=20,
    )
    node = (await _nodes(engine))[("note", note.id)]
    assert node.text == "Friday dinner\n- the noodle place [1]"
    assert (node.at_ms, node.exclude_persons) == (20, ["member-c"])
    # The free-text anchor is not a resolved person: no `about` edge from it.
    assert await _edges(engine, "note", note.id) == {
        ("note", note.id, "in_room", "room", _ROOM),
        ("note", note.id, "tracks", "event", event_id),
        ("note", note.id, "cites", "message", "1"),
    }

    successor = await _note(store, "Friday dinner, booked", "- booked [1]")
    assert await store.supersede(
        key=_UNIT, target=note.id, replaced_by=successor.id,
        because=NoteSupersedeReason.RETIRED_CLOSED, source=None, now_ms=30,
        expected_head=revision.id,
    ) == 1
    assert (await _nodes(engine))[("note", note.id)].state == "superseded"
    assert ("note", successor.id, "supersedes", "note", note.id) in await _edges(
        engine, "note", note.id,
    )
    # Re-projecting the successor keeps the edge its predecessor's column owns.
    await store.append_revision(
        unit=_UNIT, note_id=successor.id, body="- booked for eight [1]",
        parent_revision_id=successor.head_revision_id, established_by="tag:member-a",
        now_ms=40,
    )
    assert ("note", successor.id, "supersedes", "note", note.id) in await _edges(
        engine, "note", note.id,
    )

    lone = await _note(store, "Saturday hike", "- maybe [1]")
    await store.supersede(
        key=_UNIT, target=lone.id, replaced_by=None,
        because=NoteSupersedeReason.RETIRED_EXPIRED, source=None, now_ms=50,
    )
    assert (await _nodes(engine))[("note", lone.id)].state == "retired"


async def test_a_merge_projects_the_survivor_and_the_folded_duplicate(engine):
    store = ProjectingNoteStore(engine)
    survivor = await _note(store, "Trip plan", "- dates [1]")
    duplicate = await _note(store, "Trip plans", "- budget [1]")
    await store.merge_into(
        unit=_UNIT, survivor_id=survivor.id, survivor_head=survivor.head_revision_id,
        duplicate_id=duplicate.id, duplicate_head=duplicate.head_revision_id,
        body="- dates [1]\n- budget [1]", anchor_date=20261020, revisit_at=99,
        reset_strikes=False, established_by="cognition", now_ms=60,
    )
    nodes = await _nodes(engine)
    assert nodes[("note", survivor.id)].text == "Trip plan\n- dates [1]\n- budget [1]"
    assert nodes[("note", duplicate.id)].state == "superseded"
    assert ("note", survivor.id, "supersedes", "note", duplicate.id) in await _edges(
        engine, "note", duplicate.id,
    )


async def test_a_note_cites_what_its_head_revision_cites(engine):
    """Step 4 of the unified-memory sequence: a note revision stores its
    citations as a memo revision does, and the index draws `cites` edges from
    the HEAD's, so a walk out of a cited message reaches the note. A revision
    that stops citing a message takes its edge away; a merge's folded body
    cites what both notes rested on."""
    first, second = await _said(engine), await _said(engine, "or saturday?")
    store = ProjectingNoteStore(engine)
    note = await _note(
        store, "Weekend dinner",
        f"## Decided\n## Open\n- which day [{first}, rollup(outing|x|a/b)]",
    )
    assert await _citations(engine, note.head_revision_id) == [first, "rollup(outing|x|a/b)"]
    cites = {e for e in await _edges(engine, "note", note.id) if e[2] == "cites"}
    assert cites == {
        ("note", note.id, "cites", "message", first),
        ("note", note.id, "cites", "outing", "x|a/b"),
    }

    revision = await store.append_revision(
        unit=_UNIT, note_id=note.id, body=f"## Decided\n## Open\n- which day [{second}]",
        parent_revision_id=note.head_revision_id, established_by="tag:member-a", now_ms=20,
    )
    assert await _citations(engine, revision.id) == [second]
    cites = {e for e in await _edges(engine, "note", note.id) if e[2] == "cites"}
    assert cites == {("note", note.id, "cites", "message", second)}

    other = await _note(store, "Weekend dinners", f"## Decided\n## Open\n- who [{first}]")
    folded = await store.merge_into(
        unit=_UNIT, survivor_id=note.id, survivor_head=revision.id,
        duplicate_id=other.id, duplicate_head=other.head_revision_id,
        body=f"## Decided\n## Open\n- which day [{second}]\n- who [{first}]",
        anchor_date=20261020, revisit_at=99, reset_strikes=False,
        established_by="cognition", now_ms=30,
    )
    assert await _citations(engine, folded.id) == [second, first]
    cites = {e for e in await _edges(engine, "note", note.id) if e[2] == "cites"}
    assert cites == {
        ("note", note.id, "cites", "message", second),
        ("note", note.id, "cites", "message", first),
    }


async def _seed_note_with_id(
    engine: AsyncEngine, *, note: Note, body: str, established_by: str, written_at: int,
) -> None:
    """Seed a legacy note and its first revision with a fixed head id."""
    async with engine.begin() as conn:
        await conn.execute(sa.insert(NOTE).values(
            id=note.id, unit=note.unit, title=note.title,
            description=note.description, uncertainty=note.uncertainty,
            closing_condition=note.closing_condition,
            anchor_date=note.anchor_date,
            anchor_entity_ids=list(note.anchor_entity_ids),
            established_in=note.established_in, created_at=note.created_at,
            head_revision_id=note.head_revision_id, revisit_at=note.revisit_at,
        ))
        await conn.execute(sa.insert(NOTE_REVISION).values(
            id=note.head_revision_id, note_id=note.id, body=body,
            parent_revision_id=None, written_at=written_at,
            established_by=established_by, instruction_sha256=None, model=None,
            citations=list(citations_in(body)),
        ))


async def test_a_seeded_sandbox_note_is_projected(engine):
    note = Note(
        id=str(uuid4()), unit=_UNIT, title="Seeded question", description="seeded",
        uncertainty="open", closing_condition="answered", established_in="g1",
        created_at=5, head_revision_id=str(uuid4()), anchor_date=20261020,
    )
    await _seed_note_with_id(
        engine, note=note, body="- seeded body [1]", established_by="seed", written_at=5,
    )
    async with engine.begin() as conn:
        await memory_index.project(conn, "note", note.id)
    node = (await _nodes(engine))[("note", note.id)]
    assert (node.unit, node.text) == (_UNIT, "Seeded question\n- seeded body [1]")
    assert await _citations(engine, note.head_revision_id) == ["1"]
    assert ("note", note.id, "cites", "message", "1") in await _edges(engine, "note", note.id)


async def test_a_lesson_cites_messages_and_is_retired(engine):
    mid = await _said(engine)
    store = ProjectingLessonStore(engine)
    lesson = await store.create(
        unit=_UNIT, body="ask before booking", citations=(mid, "response:7"),
        written_at=10, established_by="lessons",
    )
    sid = str(lesson.id)
    node = (await _nodes(engine))[("lesson", sid)]
    assert (node.unit, node.text, node.state) == (_UNIT, "ask before booking", "live")
    assert await _edges(engine, "lesson", sid) == {("lesson", sid, "cites", "message", mid)}

    await store.append(
        lesson_id=sid, expected_seq=1, body="ask before booking", citations=(mid,),
        state="retired", retired_by="session", relearn_after=None, note=None,
        written_at=20, established_by="lessons",
    )
    assert (await _nodes(engine))[("lesson", sid)].state == "retired"


_MK = "district:旺角 / Mong Kok"
_KLN = "city:九龍 / Kowloon"


async def test_a_failed_notebook_projection_queues_and_the_entry_stands(engine, monkeypatch):
    async def broken(conn: Any, source_id: str) -> None:
        raise RuntimeError("index down")

    monkeypatch.setitem(memory_index._PROJECTORS, "lesson", broken)
    lesson = await ProjectingLessonStore(engine).create(
        unit=_UNIT, body="still written", citations=("1",), written_at=10,
        established_by="lessons",
    )
    assert (await ProjectingLessonStore(engine).get(lesson_id=str(lesson.id))) is not None
    async with engine.connect() as conn:
        queued = (await conn.execute(sa.select(
            MEMORY_PROJECTION_QUEUE.c.kind, MEMORY_PROJECTION_QUEUE.c.source_id,
            MEMORY_PROJECTION_QUEUE.c.last_error,
        ))).all()
    assert [tuple(q) for q in queued] == [("lesson", str(lesson.id), "RuntimeError")]
    assert ("lesson", str(lesson.id)) not in await _nodes(engine)
