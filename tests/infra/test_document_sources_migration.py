"""0245_document_sources on a database that already holds documents."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.migrations_runner import alembic_config

_BEFORE, _REVISION = "0244_graph_words", "0245_document_sources"
_DOCUMENTS = 200


def _connect(url: str) -> sa.Engine:
    return sa.create_engine(make_url(url).set(drivername="postgresql+psycopg"))


def _document(conn: sa.Connection, n: int) -> UUID:
    document_id = uuid4()
    conn.execute(sa.text(
        "INSERT INTO documents (id, platform, conversation_id, created_by) "
        "VALUES (:id, 'signal', 'games', 'ann')"), {"id": document_id})
    for revision in (1, 2):
        conn.execute(sa.text(
            "INSERT INTO document_revision "
            "(document_id, revision, title, spec, text, sha256, media, written_by) VALUES "
            "(:id, :n, :title, '{\"version\": 1}', :text, repeat('a', 64), '{}', 'tag:1')"),
            {"id": document_id, "n": revision, "title": f"Plan {n}", "text": f"{n}.{revision}"})
    return document_id


def _held(conn: sa.Connection) -> list[Any]:
    """Every document, revision and search row, without the new column."""
    return [conn.execute(sa.text(sql)).all() for sql in (
        "SELECT to_jsonb(d)::text FROM documents d ORDER BY id",
        "SELECT (to_jsonb(r) - 'sources')::text FROM document_revision r "
        "ORDER BY document_id, revision",
        "SELECT to_jsonb(s)::text FROM graph_search s ORDER BY 1")]


def test_documents_keep_their_text_and_say_nothing_of_where_they_are_from(
    empty_pg_url: str,
) -> None:
    command.upgrade(alembic_config(empty_pg_url), _BEFORE)
    engine = _connect(empty_pg_url)
    try:
        with engine.begin() as conn:
            for n in range(_DOCUMENTS):
                _document(conn, n)
            files = conn.execute(sa.text(
                "SELECT pg_relation_filenode('document_revision')")).scalar_one()
        with engine.connect() as conn:
            before = _held(conn)
        started = time.monotonic()
        command.upgrade(alembic_config(empty_pg_url), _REVISION)
        took = time.monotonic() - started
        with engine.connect() as conn:
            assert _held(conn) == before
            assert len(before[1]) == 2 * _DOCUMENTS
            assert conn.execute(sa.text(
                "SELECT count(*) FROM document_revision WHERE sources IS NOT NULL",
            )).scalar_one() == 0
            # The table was not written anew, so nobody waited for its size.
            assert conn.execute(sa.text(
                "SELECT pg_relation_filenode('document_revision')")).scalar_one() == files
        assert took < 10
        with (pytest.raises(sa.exc.IntegrityError, match="ck_document_revision_sources"),
              engine.begin() as conn):
            conn.execute(sa.text("UPDATE document_revision SET sources = '\"x\"'"))
        command.downgrade(alembic_config(empty_pg_url), _BEFORE)
        with engine.connect() as conn:
            assert _held(conn) == before
    finally:
        engine.dispose()


def test_it_gives_up_at_once_while_a_document_is_being_written(empty_pg_url: str) -> None:
    command.upgrade(alembic_config(empty_pg_url), _BEFORE)
    engine = _connect(empty_pg_url)
    try:
        with engine.begin() as writing:
            _document(writing, 1)
            started = time.monotonic()
            with pytest.raises(sa.exc.DBAPIError, match="lock timeout"):
                command.upgrade(alembic_config(empty_pg_url), _REVISION)
            assert time.monotonic() - started < 10
        command.upgrade(alembic_config(empty_pg_url), _REVISION)
        with engine.connect() as conn:
            assert len(_held(conn)[1]) == 2
    finally:
        engine.dispose()
