"""Contract suite for keyset-paged `DocumentStore.page_visible` (fake and real Postgres)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.documents import DocumentCursor, DocumentSummary, RevisionIn
from nora.infra.sql import documents as sql_documents
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import DOCUMENT_REVISION, DOCUMENTS
from nora.testing import FakeDocumentStore

SHA_A = "a" * 64
SHA_B = "b" * 64
ROOM_A = ("signal", "room-a")
ROOM_B = ("signal", "room-b")


def _rev(title: str, sha: str = SHA_A, *, text: str | None = None) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec={"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": []}},
        text=title if text is None else text,
        sha256=sha,
        media=(),
        written_by="tag:1",
    )


@pytest.fixture(params=["fake", "sql"])
async def store_and_clock(_pg_engine_scope: Any, request: pytest.FixtureRequest) -> Any:
    if request.param == "fake":
        store = FakeDocumentStore()

        async def _set_time(doc_id: UUID, rev_num: int, at: datetime) -> None:
            revs = store._revisions[doc_id]
            rev_in, _ = revs[rev_num - 1]
            revs[rev_num - 1] = (rev_in, at)
            if rev_num == 1:  # the first revision's time is the document's creation time
                store._rooms[doc_id] = (*store._rooms[doc_id][:3], at)

        yield store, _set_time
        await store.aclose()
    else:
        clean_pg_url = request.getfixturevalue("clean_pg_url")
        run_migrations(clean_pg_url)
        engine = create_sql_engine(clean_pg_url)
        store = SqlDocumentStore(engine)

        async def _set_time(doc_id: UUID, rev_num: int, at: datetime) -> None:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.update(DOCUMENT_REVISION)
                    .where(
                        DOCUMENT_REVISION.c.document_id == doc_id,
                        DOCUMENT_REVISION.c.revision == rev_num,
                    )
                    .values(recorded_at=at)
                )
                if rev_num == 1:
                    await conn.execute(
                        sa.update(DOCUMENTS).where(DOCUMENTS.c.id == doc_id).values(recorded_at=at)
                    )

        yield store, _set_time
        await store.aclose()


async def _create(
    store: FakeDocumentStore | SqlDocumentStore,
    *,
    doc_id: UUID | None = None,
    created_by: str = "person_a",
    room: tuple[str, str] = ROOM_A,
    title: str = "Doc",
    text: str | None = None,
) -> UUID:
    chosen = doc_id or uuid4()
    await store.create(
        document_id=chosen,
        platform=room[0],
        conversation_id=room[1],
        created_by=created_by,
        revision=_rev(title, text=text),
    )
    return chosen


async def test_page_visible_walks_once_with_time_ties_revision_and_archive(
    store_and_clock: Any,
) -> None:
    store, set_time = store_and_clock
    # Fixed UUIDs so ascending id order on timestamp ties is deterministic.
    id_newest = UUID("00000000-0000-4000-8000-000000000001")
    id_tie_1 = UUID("00000000-0000-4000-8000-000000000010")
    id_tie_2 = UUID("00000000-0000-4000-8000-000000000020")
    id_tie_3 = UUID("00000000-0000-4000-8000-000000000030")
    id_hidden = UUID("00000000-0000-4000-8000-000000000040")
    id_oldest = UUID("00000000-0000-4000-8000-000000000050")

    for doc_id, label in (
        (id_newest, "newest"),
        (id_tie_3, "tie-3"),
        (id_tie_1, "tie-1"),
        (id_tie_2, "tie-2"),
        (id_hidden, "will-archive"),
        (id_oldest, "oldest"),
    ):
        await _create(store, doc_id=doc_id, title=label)

    t_newest = datetime(2026, 9, 1, 12, 0, 10, 500000, tzinfo=UTC)
    t_tie = datetime(2026, 9, 1, 12, 0, 5, 123456, tzinfo=UTC)
    t_hidden = datetime(2026, 9, 1, 12, 0, 2, 0, tzinfo=UTC)
    t_oldest = datetime(2026, 9, 1, 12, 0, 1, 0, tzinfo=UTC)
    await set_time(id_newest, 1, t_newest)
    await set_time(id_tie_1, 1, t_tie)
    await set_time(id_tie_2, 1, t_tie)
    await set_time(id_tie_3, 1, t_tie)
    await set_time(id_hidden, 1, t_hidden)
    await set_time(id_oldest, 1, t_oldest)

    rooms = frozenset({ROOM_A})
    page_1 = await store.page_visible(person_id="person_a", rooms=rooms, limit=2)
    assert [d.id for d in page_1.items] == [id_newest, id_tie_1]
    assert page_1.has_more is True

    # Mid-walk: revise a document already returned and one not yet returned (a revision never
    # moves a document in the walk), and archive a later one.
    for doc_id in (id_newest, id_tie_3):
        revised = await store.add_revision(
            document_id=doc_id, base_revision=1, revision=_rev("revised", SHA_B),
        )
        assert revised.status == "ok"
    assert await store.set_state(document_id=id_hidden, state="archived", set_by="person_a")

    cursor_1 = page_1.next
    assert cursor_1 is not None
    page_2 = await store.page_visible(person_id="person_a", rooms=rooms, limit=2, after=cursor_1)
    assert [d.id for d in page_2.items] == [id_tie_2, id_tie_3]
    assert page_2.has_more is True

    cursor_2 = page_2.next
    assert cursor_2 is not None
    page_3 = await store.page_visible(person_id="person_a", rooms=rooms, limit=2, after=cursor_2)
    assert [d.id for d in page_3.items] == [id_oldest]
    assert page_3.has_more is False

    seen: list[DocumentSummary] = [*page_1.items, *page_2.items, *page_3.items]
    assert [d.id for d in seen] == [id_newest, id_tie_1, id_tie_2, id_tie_3, id_oldest]
    assert id_hidden not in {d.id for d in seen}

    # A new walk sees the newest revisions first.
    fresh = await store.page_visible(person_id="person_a", rooms=rooms, limit=2)
    assert [d.id for d in fresh.items] == [id_tie_3, id_newest]


async def test_page_visible_enforces_visibility_state_and_literal_search(
    store_and_clock: Any,
) -> None:
    store, _set_time = store_and_clock
    doc_a = await _create(
        store,
        created_by="person_a",
        room=ROOM_A,
        title="Room A report",
        text="100% literal_match_token",
    )
    doc_decoy = await _create(
        store,
        created_by="person_a",
        room=ROOM_A,
        title="Room A decoy",
        text="100X literalXmatchXtoken",
    )
    doc_archived = await _create(
        store, created_by="person_a", room=ROOM_A, title="Archived note",
    )
    assert await store.set_state(document_id=doc_archived, state="archived", set_by="person_a")
    doc_deleted = await _create(
        store, created_by="person_a", room=ROOM_A, title="Deleted note",
    )
    assert await store.set_state(document_id=doc_deleted, state="deleted", set_by="person_a")
    doc_b = await _create(
        store, created_by="person_b", room=ROOM_B, title="Room B secret",
    )

    # Literal search matches `%` and `_` literally, never as SQL wildcards.
    search_page = await store.page_visible(
        person_id="person_a",
        rooms=frozenset({ROOM_A}),
        limit=10,
        query="% literal_match_token",
    )
    assert [d.id for d in search_page.items] == [doc_a]
    assert doc_decoy not in {d.id for d in search_page.items}

    # Archived state lists only archived documents; deleted never appears.
    archived_page = await store.page_visible(
        person_id="person_a",
        rooms=frozenset({ROOM_A}),
        limit=10,
        state="archived",
    )
    assert [d.id for d in archived_page.items] == [doc_archived]
    assert archived_page.has_more is False

    # A cursor from person B's page reveals nothing of person B's to person A.
    b_page = await store.page_visible(
        person_id="person_b", rooms=frozenset({ROOM_B}), limit=1,
    )
    assert [d.id for d in b_page.items] == [doc_b]
    b_doc = b_page.items[0]
    foreign_cursor = DocumentCursor(b_doc.updated_at, b_doc.updated_at, b_doc.id)
    a_with_b_cursor = await store.page_visible(
        person_id="person_a",
        rooms=frozenset({ROOM_A}),
        limit=10,
        after=foreign_cursor,
    )
    assert doc_b not in {d.id for d in a_with_b_cursor.items}
    assert doc_deleted not in {d.id for d in a_with_b_cursor.items}


async def test_page_history_walks_revisions_newest_first(store_and_clock: Any) -> None:
    store, _set_time = store_and_clock
    doc = await _create(store, title="v1")
    for n in range(2, 6):
        outcome = await store.add_revision(
            document_id=doc, base_revision=n - 1, revision=_rev(f"v{n}", SHA_A if n % 2 else SHA_B),
        )
        assert outcome.status == "ok"
    first = await store.page_history(document_id=doc, before=None, limit=2)
    assert [r.revision for r in first.items] == [5, 4] and first.has_more is True
    second = await store.page_history(document_id=doc, before=4, limit=2)
    assert [r.revision for r in second.items] == [3, 2] and second.has_more is True
    last = await store.page_history(document_id=doc, before=2, limit=2)
    assert [r.revision for r in last.items] == [1] and last.has_more is False
    assert (await store.page_history(document_id=uuid4(), before=None, limit=2)).items == ()


async def _open_revision(writer: AsyncConnection, doc_id: UUID) -> None:
    """Insert a second revision on ``writer`` and leave its transaction open."""
    await writer.execute(sa.insert(DOCUMENT_REVISION).values(
        document_id=doc_id, revision=2, title="r2", spec=_rev("r2").spec, text="r2",
        sha256=SHA_B, media=[], written_by="tag:1"))


async def _blocked_page(engine: AsyncEngine, page: Any) -> asyncio.Task[Any]:
    """Start a first page; return once it waits on the open writer (or has answered)."""
    task = asyncio.create_task(page)
    waiting = sa.text("SELECT count(*) FROM pg_locks WHERE NOT granted"
                      " AND relation = 'document_revision'::regclass")
    async with engine.connect() as probe:
        for _ in range(500):
            if await probe.scalar(waiting) or task.done():
                break
            await asyncio.sleep(0.01)
    return task


async def test_a_revision_open_when_the_walk_starts_cannot_skip_its_document(
    _pg_engine_scope: Any, clean_pg_url: str,
) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    store = SqlDocumentStore(engine)
    rooms = frozenset({ROOM_A})
    try:
        doc_b = await _create(store, title="b")
        doc_a = await _create(store, title="a")
        async with engine.connect() as writer:
            await _open_revision(writer, doc_b)  # stamped now, committed after page one starts
            first_page = await _blocked_page(
                engine, store.page_visible(person_id="person_a", rooms=rooms, limit=1))
            await writer.commit()
        first = await first_page
        assert first.next is not None
        rest = await store.page_visible(
            person_id="person_a", rooms=rooms, limit=1, after=first.next)
        assert [d.id for d in (*first.items, *rest.items)] == [doc_b, doc_a]
    finally:
        await store.aclose()


async def test_an_unrelated_open_revision_hides_no_committed_document(
    _pg_engine_scope: Any, clean_pg_url: str,
) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    store = SqlDocumentStore(engine)
    try:
        doc_b = await _create(store, title="b", room=ROOM_B, created_by="person_b")
        async with engine.connect() as writer:
            await _open_revision(writer, doc_b)  # Bob's revision in a room Alice is not in
            doc_a = await _create(store, title="a")
            listed = await _blocked_page(engine, store.page_visible(
                person_id="person_a", rooms=frozenset({ROOM_A}), limit=5, query="a"))
            await writer.commit()
        page = await listed
        assert [d.id for d in page.items] == [doc_a] and page.has_more is False
    finally:
        await store.aclose()


async def test_a_walk_that_cannot_wait_out_a_writer_is_unavailable(
    _pg_engine_scope: Any, clean_pg_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    store = SqlDocumentStore(engine)
    monkeypatch.setattr(sql_documents, "_WALK_LOCK_WAIT", "50ms")
    try:
        doc = await _create(store, title="a")
        async with engine.connect() as writer:
            await _open_revision(writer, doc)
            with pytest.raises(DBAPIError, match="lock timeout"):
                await store.page_visible(
                    person_id="person_a", rooms=frozenset({ROOM_A}), limit=5)
            await writer.rollback()
    finally:
        await store.aclose()
