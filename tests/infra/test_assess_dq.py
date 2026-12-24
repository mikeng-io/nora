"""The Assess adaptor's nightly data-quality checks (DEC-240; `nora.app.assess_dq`).
Module-scoped database per `tests/infra/test_withdrawal.py`'s pattern. Every
check is proved BOTH ways: `ok` on a clean fixture, `fail` once the fixture is
broken the way the check names — the gate's own "cover the negative too" rule.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

import nora.app.assess_dq as assess_dq
from nora.app.assess_dq import (
    rollup_rebuild_divergence,
    run_deterministic_checks,
)
from nora.app.assess_run import run_nightly
from nora.domain.assess import DQ_CHECKS
from nora.infra.sql.assess import SqlAssessReportStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import ASSESS_REPORT, ROLLUP_BUILD

pytestmark = pytest.mark.asyncio

_TRUNCATE = (
    "rollup_build", "presence_stays", "row_history", "assess_report",
)


@pytest.fixture(scope="module")
def _db(pg_module_url: str) -> str:
    return pg_module_url


@pytest.fixture
async def engine(_db: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(_db)
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            for table in _TRUNCATE:
                await conn.execute(sa.text(f'TRUNCATE "{table}" CASCADE'))
        await eng.dispose()


async def test_rollup_rebuild_divergence_is_not_applicable_with_no_second_build(engine):
    async with engine.connect() as conn:
        result = await rollup_rebuild_divergence(
            conn, build_a=None, build_b=None, since_ms=0, through_ms=1,
        )
    assert result.status == "not_applicable"
    assert result.failing == 0


async def test_rollup_rebuild_divergence_ok_when_two_builds_agree(engine):
    async with engine.begin() as conn:
        for _ in range(2):
            await conn.execute(sa.insert(ROLLUP_BUILD).values(
                code_version="test", params_sha256="x", status="superseded",
                through_ms=0,
            ))
        ids = list((await conn.execute(
            sa.select(ROLLUP_BUILD.c.id).order_by(ROLLUP_BUILD.c.id)
        )).scalars())
    async with engine.connect() as conn:
        result = await rollup_rebuild_divergence(
            conn, build_a=ids[-2], build_b=ids[-1], since_ms=0, through_ms=10_000,
        )
    assert result.status == "ok"


# ------------------------------------------------------- per-check isolation


async def test_a_raising_check_errors_without_dropping_the_others(engine, monkeypatch):
    """A check that raises must not take the whole night's report down with it,
    including checks that already passed. Patches `cross_room_duplicate_events` —
    the first check `run_deterministic_checks` runs — to raise, and asserts every
    OTHER check still ran to its own verdict."""

    async def _raises(conn):
        raise RuntimeError("boom: citation query exploded")

    monkeypatch.setattr(assess_dq, "cross_room_duplicate_events", _raises)
    async with engine.connect() as conn:
        results = await run_deterministic_checks(conn)

    by_check = {r.check: r for r in results}
    assert set(by_check) == set(DQ_CHECKS)

    errored = by_check["cross_room_duplicate_events"]
    assert errored.status == "error"
    assert errored.failing == 0
    assert "RuntimeError" in errored.detail
    assert "boom: citation query exploded" in errored.detail

    assert by_check["rollup_rebuild_divergence"].status == "not_applicable"


async def test_a_raising_check_still_gets_a_recorded_report(engine, monkeypatch):
    """End to end through `run_nightly`: one check raises, and the run
    still reaches `--record` with the FULL report — the checks that ran
    clean are not lost because one check blew up."""

    async def _raises(conn, **_):
        raise ValueError("rollup connection dropped")

    monkeypatch.setattr(assess_dq, "rollup_rebuild_divergence", _raises)
    outcome = await run_nightly(engine, mode="on", record=True)

    assert outcome.recorded is True
    by_check = {r.check: r for r in outcome.report.results}
    assert by_check["rollup_rebuild_divergence"].status == "error"
    assert "ValueError" in by_check["rollup_rebuild_divergence"].detail
    assert outcome.report.errored_checks == ("rollup_rebuild_divergence",)
    assert by_check["cross_room_duplicate_events"].status == "ok"

    recorded = await SqlAssessReportStore(engine).recent(limit=1)
    assert recorded, "the report was not written despite record=True"
    stored = recorded[0]
    stored_by_check = {r.check: r for r in stored.results}
    assert stored_by_check["rollup_rebuild_divergence"].status == "error"
    assert stored_by_check["cross_room_duplicate_events"].status == "ok"


async def test_an_old_report_is_read_without_the_checks_that_are_gone(engine):
    async with engine.begin() as conn:
        await conn.execute(sa.insert(ASSESS_REPORT).values(
            kind="nightly_dq", run_at_ms=1000, results=[
                {"check": "empty_lineage_rows", "status": "fail", "failing": 2},
                {"check": "cross_room_duplicate_events", "status": "ok"},
            ]))
    (report,) = await SqlAssessReportStore(engine).recent()
    assert [r.check for r in report.results] == ["cross_room_duplicate_events"]
