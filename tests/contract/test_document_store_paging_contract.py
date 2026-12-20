"""Contract suite for keyset-paged `DocumentStore.page_visible` (fake and real Postgres)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.domain.documents import DocumentCursor, DocumentSummary, RevisionIn
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import DOCUMENT_REVISION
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

    # Mid-walk: revise a document already returned (moves it even newer) and archive a later one.
    revised = await store.add_revision(
        document_id=id_newest, base_revision=1, revision=_rev("newest-v2", SHA_B),
    )
    assert revised.status == "ok"
    assert await store.set_state(document_id=id_hidden, state="archived", set_by="person_a")

    cursor_1 = DocumentCursor(page_1.items[-1].updated_at, page_1.items[-1].id)
    page_2 = await store.page_visible(person_id="person_a", rooms=rooms, limit=2, after=cursor_1)
    assert [d.id for d in page_2.items] == [id_tie_2, id_tie_3]
    assert page_2.has_more is True

    cursor_2 = DocumentCursor(page_2.items[-1].updated_at, page_2.items[-1].id)
    page_3 = await store.page_visible(person_id="person_a", rooms=rooms, limit=2, after=cursor_2)
    assert [d.id for d in page_3.items] == [id_oldest]
    assert page_3.has_more is False

    seen: list[DocumentSummary] = [*page_1.items, *page_2.items, *page_3.items]
    assert [d.id for d in seen] == [id_newest, id_tie_1, id_tie_2, id_tie_3, id_oldest]
    assert id_hidden not in {d.id for d in seen}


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
    foreign_cursor = DocumentCursor(b_page.items[0].updated_at, b_page.items[0].id)
    a_with_b_cursor = await store.page_visible(
        person_id="person_a",
        rooms=frozenset({ROOM_A}),
        limit=10,
        after=foreign_cursor,
    )
    assert doc_b not in {d.id for d in a_with_b_cursor.items}
    assert doc_deleted not in {d.id for d in a_with_b_cursor.items}
