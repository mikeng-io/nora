"""Shared contract for the source health log.

`nora.infra.sql.source_health.SqlSourceHealthLog` over real Postgres and
`nora.testing.stimuli.InMemorySourceHealthLog`. The property: a row is
appended with what it was told, and a write that fails answers False rather
than raising (health is recorded beside the work it describes and must never
stop it).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.ports import HealthTransition
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.testing.source_health import InMemorySourceHealthLog

NOW = 1_790_000_000_000


@pytest.fixture(params=["memory", "sql"])
async def log_and_rows(_pg_engine_scope, request: Any) -> AsyncIterator[tuple[Any, Any]]:
    if request.param == "memory":
        log = InMemorySourceHealthLog()

        async def rows() -> list[tuple[str, str, str, str, int, str]]:
            return [(r.source, r.scope, r.event, r.outcome, r.at_ms, r.detail)
                    for r in log.rows]

        yield log, rows
        return
    engine = create_sql_engine(request.getfixturevalue("clean_pg_url"))

    async def sql_rows() -> list[tuple[str, str, str, str, int, str]]:
        async with engine.connect() as conn:
            res = await conn.execute(sa.text(
                "select source, scope, event, outcome, at_ms, detail "
                "from source_health order by id"))
            return [tuple(r) for r in res.all()]  # type: ignore[misc]

    try:
        yield SqlSourceHealthLog(engine, clock=lambda: NOW / 1000), sql_rows
    finally:
        await engine.dispose()


async def test_a_poll_and_a_transition_are_recorded_in_order(log_and_rows):
    log, rows = log_and_rows
    assert await log.record(source="presence", scope="c1", event="poll",
                            outcome="ok", at_ms=NOW)
    assert await log.record(source="signal", scope="", event="transition",
                            outcome="down", at_ms=NOW + 1, detail="socket closed")
    assert await rows() == [
        ("presence", "c1", "poll", "ok", NOW, ""),
        ("signal", "", "transition", "down", NOW + 1, "socket closed"),
    ]


async def test_transitions_read_back_one_source_from_a_time_oldest_first(log_and_rows):
    log, _ = log_and_rows
    await log.record(source="social.instagram", scope="", event="transition",
                     outcome="up", at_ms=NOW)
    await log.record(source="social.instagram", scope="", event="poll",
                     outcome="ok", at_ms=NOW + 1)
    await log.record(source="signal", scope="", event="transition",
                     outcome="down", at_ms=NOW + 2)
    await log.record(source="social.instagram", scope="story", event="transition",
                     outcome="stale_query", at_ms=NOW + 3, detail="stale_query")
    got = await log.transitions(source="social.instagram", since_ms=NOW + 1)
    assert got == (HealthTransition("story", "stale_query", NOW + 3),)
    assert len(await log.transitions(source="social.instagram", since_ms=NOW)) == 2


async def test_transitions_project_only_login_state(log_and_rows):
    log, _ = log_and_rows
    for offset, (outcome, detail) in enumerate((
        ("halted", "session"), ("up", "clean_probe"),
        ("backed_off", "Private provider detail 1234s"),
        ("backed_off", "Private provider detail invalid"), ("backed_off", ""),
        ("backed_off", "123s\n"),
    )):
        assert await log.record(source="social.instagram", scope="", event="transition",
                                outcome=outcome, at_ms=NOW + offset, detail=detail)
    assert await log.transitions(source="social.instagram", since_ms=NOW) == (
        HealthTransition("", "halted", NOW, marker="session"),
        HealthTransition("", "up", NOW + 1, marker="clean_probe"),
        HealthTransition("", "backed_off", NOW + 2, backoff_seconds=1234),
        HealthTransition("", "backed_off", NOW + 3),
        HealthTransition("", "backed_off", NOW + 4),
        HealthTransition("", "backed_off", NOW + 5),
    )


async def test_a_failed_write_answers_false_and_never_raises(clean_pg_url):
    """The SQL half on a dead engine; the fake's `fail` switch mirrors it."""
    engine = create_sql_engine(clean_pg_url.replace("/t_", "/missing_t_"))
    try:
        ok = await SqlSourceHealthLog(engine).record(
            source="presence", scope="c1", event="poll", outcome="ok", at_ms=NOW)
    finally:
        await engine.dispose()
    assert ok is False
    fake = InMemorySourceHealthLog()
    fake.fail = True
    assert await fake.record(source="presence", scope="c1", event="poll",
                             outcome="ok", at_ms=NOW) is False
    assert fake.rows == []


@pytest.mark.parametrize(("source", "scope", "outcome", "detail", "was_up"), [
    ("signal", "", "up", "", True),
    ("signal", "", "stale", "", True),
    ("signal", "", "degraded", "", True),
    ("signal", "", "signed_out", "account_lost", True),  # the proof outlives the readings before it
    ("signal", "", "signed_out", "account_unread", False),
    ("signal", "", "signed_out", "qr", False),
    ("signal", "", "down", "", False),
    ("signal", "status", "up", "", False),
    ("telegram", "", "up", "", False),
])
async def test_only_a_reading_of_a_connected_account_says_a_platform_was_up(
    clean_pg_url, source, scope, outcome, detail, was_up,
):
    engine = create_sql_engine(clean_pg_url)
    try:
        log = SqlSourceHealthLog(engine)
        assert await log.was_up("signal") is False
        assert await log.record(source=source, scope=scope, event="transition",
                                outcome=outcome, at_ms=NOW, detail=detail)
        assert await log.was_up("signal") is was_up
    finally:
        await engine.dispose()
