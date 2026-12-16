"""A note citing a rollup row inherits the rollup lineage.

Real Postgres, one migrated database truncated between tests
(`test_withdrawal.py`'s pattern). Names are invented and no message is quoted.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import psycopg
import pytest
import sqlalchemy as sa

from nora.domain.lineage import Lineage, message
from nora.domain.models import NormalizedMessage
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import run_migrations
from nora.infra.sql.schema import (
    PRESENCE_STAYS,
    ROLLUP_BUILD,
)

pytestmark = pytest.mark.asyncio

ROOM_A = "signal:ga"
ROOM_B = "signal:gb"
T0 = datetime(2026, 10, 2, 11, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def _db(pg_admin: Any) -> Iterator[str]:
    dbname = "t_event_citations_" + uuid4().hex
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
                "event_revision", "event_rsvps", "events", "messages",
                "presence_stays", "rollup_colocation", "rollup_build", "reminders",
                "note_revision", "note", "row_history",
            ):
                await conn.execute(sa.text(f'TRUNCATE "{table}" CASCADE'))
        await eng.dispose()


async def _message(engine: Any, *, conversation_id: str, ts: int = 1000,
                   person: str = "ada") -> int:
    return await SqlRecordStore(engine).append(
        message=NormalizedMessage(
            "signal", conversation_id, "group", "+1", "Ada", ts, "hi", {},
        ),
        person_id=person,
    )


async def _seed_rollup(engine: Any) -> int:
    async with engine.begin() as conn:
        build = (await conn.execute(sa.select(ROLLUP_BUILD.c.id).where(
            ROLLUP_BUILD.c.status == "current"))).scalar()
        if build is None:
            build = (await conn.execute(sa.insert(ROLLUP_BUILD).values(
                code_version="t", params_sha256="x", status="current",
            ).returning(ROLLUP_BUILD.c.id))).scalar_one()
    return int(build)


# ---------------------------------------------------------------------------
# the service paths
# ---------------------------------------------------------------------------

async def test_a_note_citing_a_rollup_row_takes_the_rows_lineage(engine):
    """A note resting on a presence row brings the row's own entries into its
    lineage, not its messages alone; a key that resolves to nothing is
    unresolved, not widened."""
    from nora.infra.sql.notes import SqlNoteStore

    build = await _seed_rollup(engine)
    start_ms = int(datetime(2026, 10, 2, 11, 0, tzinfo=UTC).timestamp() * 1000)
    end_ms = start_ms + 7_200_000
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            subject_id="p_ada", person_id="p_ada", circle_id="c", started_ts=start_ms,
            ended_ts=end_ms, lat=0.0, lng=0.0, radius_m=50.0, fix_count=3,
            build_id=build, build_lineage=[["presence", "p_ada", None]],
        ))
    hk = timezone(timedelta(hours=8))

    def hkt(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, hk).isoformat(timespec="seconds")

    stay = f"stay|p_ada|{hkt(start_ms)}/{hkt(end_ms)}"
    gone = f"stay|p_ada|{hkt(start_ms + 60_000)}/{hkt(end_ms)}"
    mid = await _message(engine, conversation_id="ga")
    notes = SqlNoteStore(engine)
    note = await notes.create(
        unit="u", title="t", description="d", uncertainty="open",
        closing_condition="c", established_in="signal:ga",
        body=f"a claim [{mid}, rollup({stay})]", established_by="test", now_ms=1000,
        anchor_date=20261002,
    )
    async with engine.connect() as conn:
        head = (await conn.execute(sa.text(
            "SELECT lineage FROM note WHERE id = :i"), {"i": note.id})).scalar_one()
    section = Lineage.from_json(head).section("row")
    assert any(e.kind == "presence" and e.subject == "p_ada" for e in section)
    assert message(ROOM_A) in section
    # A key that names no current row is unresolved at the origin.
    second = await notes.create(
        unit="u", title="t2", description="d", uncertainty="open",
        closing_condition="c", established_in="signal:ga",
        body=f"a claim [rollup({gone})]", established_by="test", now_ms=1000,
        anchor_date=20261002,
    )
    async with engine.connect() as conn:
        head2 = (await conn.execute(sa.text(
            "SELECT lineage FROM note WHERE id = :i"), {"i": second.id})).scalar_one()
    flat = {e.kind for e in Lineage.from_json(head2).section("row")}
    assert "unresolved" in flat and "presence" not in flat
