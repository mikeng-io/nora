"""The jobs that run or ended lately are found without reading every job there was."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.engine import create_sql_engine
from tests.infra.test_graph_reads_touch_little import _pages

NOW = datetime(2026, 12, 31, tzinfo=UTC)
#: Six thousand jobs in five rooms, one each three hours; the newest two still run.
MANY = """
    INSERT INTO compute_jobs (id, backend_job_id, task, platform, conversation_id,
        conversation_type, requester_person_id, created_at, completed_at, state, kind,
        payload)
    SELECT gen_random_uuid(), 'b' || n, repeat('t', 1500), 'signal', 'r' || (n % 5 + 1), 'group',
        'p',
        CAST(:now AS timestamptz) - n * interval '3 hours',
        CASE WHEN n > 2 THEN CAST(:now AS timestamptz) - n * interval '3 hours' END,
        CASE WHEN n > 2 THEN 'done' ELSE 'pending' END, 'subagent', '{}'
    FROM generate_series(1, 6000) n"""


@pytest.mark.parametrize(("days", "rooms", "found"), [(1, 1, 1), (30, 5, 50)])
async def test_a_look_for_jobs_reads_those_of_its_time(clean_pg_url, days, rooms, found) -> None:
    engine = create_sql_engine(clean_pg_url)
    async with engine.begin() as conn:
        await conn.execute(sa.text(MANY), {"now": NOW})
        await conn.execute(sa.text("ANALYZE compute_jobs"))
        table = await conn.scalar(sa.text(
            "SELECT pg_relation_size('compute_jobs') / current_setting('block_size')::int"))
    sent: list[tuple[str, Any]] = []
    sa.event.listen(engine.sync_engine, "before_cursor_execute",
                    lambda _c, _cur, statement, params, *_: sent.append((statement, params)))
    rows = await SqlComputeJobStore(engine).room_jobs(
        rooms=[f"signal:r{n}" for n in range(1, rooms + 1)],
        kind="subagent", since=NOW - timedelta(days=days), limit=50)
    assert len(rows) == found
    [asked] = [one for one in sent if "FROM compute_jobs" in one[0]]
    assert await _pages(SimpleNamespace(engine=engine), *asked) < table / 10
    await engine.dispose()
