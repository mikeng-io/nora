"""Contract suite for `DocumentStore` operations: `change_state`, `add_revision(..., operation=)`,
`operation` and `record_operation` across both `FakeDocumentStore` and Postgres `SqlDocumentStore`.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from nora.domain.documents import (
    DocumentCommitUncertainError,
    DocumentOperationIn,
    RevisionIn,
)
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import DOCUMENT_OPERATION, DOCUMENT_STATE, DOCUMENTS
from nora.testing import FakeDocumentStore

SHA_A = "a" * 64
SHA_B = "b" * 64
DIGEST_1 = "1" * 64
DIGEST_2 = "2" * 64
ROOM = ("signal", "room-ops-1")


def _rev(title: str = "Plan", sha: str = SHA_A) -> RevisionIn:
    return RevisionIn(
        title=title,
        spec={"version": 1, "root": {"type": "Page", "props": {"title": title}, "children": []}},
        text=title,
        sha256=sha,
        media=(),
        written_by="tag:1",
    )


@pytest.fixture(params=["fake", "sql"])
async def store(_pg_engine_scope: Any, request: pytest.FixtureRequest) -> Any:
    if request.param == "fake":
        s: Any = FakeDocumentStore()
    else:
        clean_pg_url = request.getfixturevalue("clean_pg_url")
        run_migrations(clean_pg_url)
        s = SqlDocumentStore(create_sql_engine(clean_pg_url))
    yield s
    await s.aclose()


async def _make(store: Any, *, title: str = "Plan") -> UUID:
    doc_id = uuid4()
    await store.create(
        document_id=doc_id,
        platform=ROOM[0],
        conversation_id=ROOM[1],
        created_by="alice",
        revision=_rev(title),
    )
    return doc_id


async def test_change_state_checks_observed_revision_and_never_undeletes_on_race(
    store: Any,
) -> None:
    doc = await _make(store)
    op_stale = DocumentOperationIn(
        actor="alice", id=uuid4(), kind="archive", subject=doc, digest=DIGEST_1, outcome="complete",
    )
    stale = await store.change_state(
        document_id=doc,
        state="archived",
        set_by="alice",
        observed_revision=2,
        allow_from_deleted=False,
        operation=op_stale,
    )
    assert stale.status == "stale_revision" and stale.current_revision == 1
    assert await store.operation(actor="alice", operation_id=op_stale.id) is None

    # Delete the document, then attempt an archive with allow_from_deleted=False: never un-deletes.
    assert await store.set_state(document_id=doc, state="deleted", set_by="alice")
    op_archive = DocumentOperationIn(
        actor="alice", id=uuid4(), kind="archive", subject=doc, digest=DIGEST_2, outcome="complete",
    )
    after_delete = await store.change_state(
        document_id=doc,
        state="archived",
        set_by="alice",
        observed_revision=1,
        allow_from_deleted=False,
        operation=op_archive,
    )
    assert after_delete.status == "not_found"
    current = await store.get(document_id=doc)
    assert current is not None and current.summary.state == "deleted"
    assert await store.operation(actor="alice", operation_id=op_archive.id) is None


async def test_concurrent_state_applies_of_one_id_leave_one_effect_and_one_record(
    store: Any,
) -> None:
    doc = await _make(store)
    op_id = uuid4()
    op = DocumentOperationIn(
        actor="alice", id=op_id, kind="archive", subject=doc, digest=DIGEST_1, outcome="complete",
    )
    r1, r2 = await asyncio.gather(
        store.change_state(
            document_id=doc,
            state="archived",
            set_by="alice",
            observed_revision=1,
            allow_from_deleted=False,
            skip_if_unchanged=True,
            operation=op,
        ),
        store.change_state(
            document_id=doc,
            state="archived",
            set_by="alice",
            observed_revision=1,
            allow_from_deleted=False,
            skip_if_unchanged=True,
            operation=op,
        ),
    )
    assert sorted((r1.status, r2.status)) == ["duplicate", "ok"]
    assert r1.operation is not None and r1.operation == r2.operation
    assert r1.operation.outcome == "complete"
    assert r1.operation.revision == 1
    assert r1.operation.state == "archived"

    # Reusing the same id with a different digest is rejected as operation_conflict.
    other = DocumentOperationIn(
        actor="alice", id=op_id, kind="delete", subject=doc, digest=DIGEST_2, outcome="complete",
    )
    conflict = await store.change_state(
        document_id=doc,
        state="deleted",
        set_by="alice",
        observed_revision=1,
        allow_from_deleted=False,
        operation=other,
    )
    assert conflict.status == "operation_conflict"
    current = await store.get(document_id=doc)
    assert current is not None and current.summary.state == "archived"

    # Another actor using the exact same operation id is completely independent.
    bob_op = DocumentOperationIn(
        actor="bob", id=op_id, kind="restore", subject=doc, digest=DIGEST_2, outcome="complete",
    )
    bob_out = await store.change_state(
        document_id=doc,
        state="active",
        set_by="bob",
        observed_revision=1,
        allow_from_deleted=False,
        operation=bob_op,
    )
    assert bob_out.status == "ok" and bob_out.operation is not None
    assert bob_out.operation.actor == "bob" and bob_out.operation.state == "active"
    alice_saved = await store.operation(actor="alice", operation_id=op_id)
    assert alice_saved is not None and alice_saved.kind == "archive"


async def test_concurrent_revision_applies_of_one_id_leave_one_revision_and_one_record(
    store: Any,
) -> None:
    doc = await _make(store, title="v1")
    op_id = uuid4()
    op = DocumentOperationIn(
        actor="alice", id=op_id, kind="restore", subject=doc, digest=DIGEST_1, outcome="complete",
    )
    r1, r2 = await asyncio.gather(
        store.add_revision(
            document_id=doc, base_revision=1, revision=_rev("v2", SHA_B), operation=op,
        ),
        store.add_revision(
            document_id=doc, base_revision=1, revision=_rev("v2", SHA_B), operation=op,
        ),
    )
    assert sorted((r1.status, r2.status)) == ["duplicate", "ok"]
    assert r1.operation is not None and r1.operation == r2.operation
    assert r1.operation.revision == 2 and r1.operation.state == "active"
    history = await store.history(document_id=doc)
    assert [h.revision for h in history] == [1, 2]


async def test_record_operation_is_idempotent_and_detects_digest_conflict(store: Any) -> None:
    doc = uuid4()
    op_id = uuid4()
    rec = DocumentOperationIn(
        actor="alice",
        id=op_id,
        kind="archive",
        subject=doc,
        digest=DIGEST_1,
        outcome="rejected",
        reason="no_such_document",
    )
    first = await store.record_operation(rec)
    second = await store.record_operation(rec)
    assert first.status == "ok" and second.status == "ok"
    assert first.record is not None and first.record == second.record
    assert first.record.reason == "no_such_document"

    different = DocumentOperationIn(
        actor="alice",
        id=op_id,
        kind="delete",
        subject=doc,
        digest=DIGEST_2,
        outcome="rejected",
        reason="no_such_document",
    )
    assert (await store.record_operation(different)).status == "conflict"
    assert await store.operation(actor="bob", operation_id=op_id) is None


async def test_sql_archive_waits_for_delete_in_flight_and_never_undeletes(
    _pg_engine_scope: Any, request: pytest.FixtureRequest,
) -> None:
    """SQL only, two real connections: a delete holds FOR UPDATE and inserts deleted; an archive
    operation waits on the lock, sees deleted once committed, and writes no state or record."""
    clean_pg_url = request.getfixturevalue("clean_pg_url")
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    s = SqlDocumentStore(engine)
    try:
        doc = await _make(s)
        conn = await engine.connect()
        trans = await conn.begin()
        await conn.execute(sa.select(DOCUMENTS.c.id).where(DOCUMENTS.c.id == doc).with_for_update())
        await conn.execute(
            sa.insert(DOCUMENT_STATE).values(document_id=doc, state="deleted", set_by="alice")
        )
        op = DocumentOperationIn(
            actor="alice", id=uuid4(), kind="archive", subject=doc, digest=DIGEST_1,
            outcome="complete",
        )
        archiving = asyncio.create_task(
            s.change_state(
                document_id=doc,
                state="archived",
                set_by="alice",
                observed_revision=1,
                allow_from_deleted=False,
                skip_if_unchanged=True,
                operation=op,
            )
        )
        await asyncio.sleep(0.3)
        assert not archiving.done()
        await trans.commit()
        await conn.close()
        out = await asyncio.wait_for(archiving, timeout=10)
        assert out.status == "not_found"
        current = await s.get(document_id=doc)
        assert current is not None and current.summary.state == "deleted"
        async with engine.connect() as check_conn:
            states = (
                await check_conn.execute(
                    sa.select(DOCUMENT_STATE.c.state).where(DOCUMENT_STATE.c.document_id == doc)
                )
            ).scalars().all()
            ops = (
                await check_conn.execute(
                    sa.select(DOCUMENT_OPERATION.c.id).where(DOCUMENT_OPERATION.c.id == op.id)
                )
            ).scalars().all()
        assert states == ["deleted"]
        assert ops == []
    finally:
        await engine.dispose()


async def test_sql_document_operation_checks_enforce_vocabularies(
    _pg_engine_scope: Any, request: pytest.FixtureRequest,
) -> None:
    """SQL only: database CHECK constraints refuse invalid kind, outcome, digest and reason."""
    clean_pg_url = request.getfixturevalue("clean_pg_url")
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    try:
        base: dict[str, Any] = {
            "actor": "alice",
            "id": uuid4(),
            "kind": "archive",
            "subject": uuid4(),
            "digest": DIGEST_1,
            "outcome": "complete",
            "reason": None,
            "revision": 1,
            "state": "archived",
        }
        bad_cases = (
            ({**base, "id": uuid4(), "kind": "purge"}, "ck_document_operation_kind"),
            ({**base, "id": uuid4(), "outcome": "unavailable"}, "ck_document_operation_outcome"),
            ({**base, "id": uuid4(), "digest": "not-hex"}, "ck_document_operation_digest"),
            (
                {**base, "id": uuid4(), "outcome": "rejected", "reason": None},
                "ck_document_operation_outcome_reason",
            ),
            (
                {**base, "id": uuid4(), "outcome": "complete", "reason": "no_such_document"},
                "ck_document_operation_outcome_reason",
            ),
        )
        for values, constraint in bad_cases:
            with pytest.raises(IntegrityError, match=constraint):
                async with engine.begin() as conn:
                    await conn.execute(sa.insert(DOCUMENT_OPERATION).values(**values))
    finally:
        await engine.dispose()


class _FaultEngine:
    """Thin proxy around a real `AsyncEngine` to inject a pre-connect refusal or a commit drop."""

    def __init__(self, inner: Any, *, mode: str) -> None:
        self._inner = inner
        self._mode = mode

    @asynccontextmanager
    async def connect(self) -> Any:
        if self._mode == "refuse_connect":
            raise ConnectionRefusedError("postgres unreachable")
        async with self._inner.connect() as conn:
            yield _CommitDropConn(conn) if self._mode == "drop_commit" else conn

    async def dispose(self) -> None:
        await self._inner.dispose()


class _CommitDropConn:
    """Proxy around a real `AsyncConnection` whose transaction commit drops after rollback."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.execute(*args, **kwargs)

    async def begin(self) -> Any:
        return _CommitDropTrans(await self._inner.begin())


class _CommitDropTrans:
    """Proxy around a real `AsyncTransaction` that raises on `commit()`."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def is_active(self) -> bool:
        return bool(self._inner.is_active)

    async def commit(self) -> None:
        await self._inner.rollback()
        raise ConnectionResetError("lost commit reply")

    async def rollback(self) -> None:
        await self._inner.rollback()


async def test_sql_pre_transaction_failure_is_not_uncertain_and_commit_failure_is_uncertain(
    _pg_engine_scope: Any, request: pytest.FixtureRequest,
) -> None:
    """SQL only: failing to enter a transaction propagates as a plain error (unavailable),
    leaving no record; an error leaving `commit()` raises `DocumentCommitUncertainError`."""
    clean_pg_url = request.getfixturevalue("clean_pg_url")
    run_migrations(clean_pg_url)
    engine = create_sql_engine(clean_pg_url)
    s = SqlDocumentStore(engine)
    try:
        doc = await _make(s)
        refused_store = SqlDocumentStore(_FaultEngine(engine, mode="refuse_connect"))  # type: ignore[arg-type]
        pre_op = DocumentOperationIn(
            actor="alice", id=uuid4(), kind="archive", subject=doc, digest=DIGEST_1,
            outcome="complete",
        )
        with pytest.raises(ConnectionRefusedError):
            await refused_store.change_state(
                document_id=doc, state="archived", set_by="alice",
                observed_revision=1, allow_from_deleted=False, operation=pre_op,
            )

        assert (await s.get(document_id=doc)).summary.state == "active"
        assert await s.operation(actor="alice", operation_id=pre_op.id) is None

        drop_store = SqlDocumentStore(_FaultEngine(engine, mode="drop_commit"))  # type: ignore[arg-type]
        lost_op = DocumentOperationIn(
            actor="alice", id=uuid4(), kind="archive", subject=doc, digest=DIGEST_2,
            outcome="complete",
        )
        with pytest.raises(DocumentCommitUncertainError):
            await drop_store.change_state(
                document_id=doc, state="archived", set_by="alice",
                observed_revision=1, allow_from_deleted=False, operation=lost_op,
            )
    finally:
        await engine.dispose()
