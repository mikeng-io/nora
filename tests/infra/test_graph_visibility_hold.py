"""One visibility hold bounds a bulk search refresh and orders it against forgets."""

import threading
import time

import psycopg
import sqlalchemy as sa
from sqlalchemy import event

from nora.infra.sql.rollups import SqlRollupStore
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import AT, PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

STAYS = 500
_ADVISORY = (
    "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'advisory'"
)


async def _build(conn, status: str) -> int:
    return await conn.scalar(sa.text(
        "INSERT INTO rollup_build (code_version, params_sha256, status)"
        " VALUES ('generated', 'generated', :status) RETURNING id"
    ), {"status": status})


async def _stays(conn, build: int, count: int) -> None:
    await conn.execute(sa.text(
        "INSERT INTO registry (id, unit, kind, table_name)"
        " SELECT 'stay:' || n, :unit, 'aggregate', 'presence_stays'"
        " FROM generate_series(1, :count) n"
    ), {"unit": UNIT, "count": count})
    await conn.execute(sa.text(
        "INSERT INTO presence_stays (subject_id, person_id, circle_id, started_ts, ended_ts,"
        " build_id, build_lineage, graph_id, unit, lat, lng, radius_m, fix_count)"
        " SELECT :person, :person, 'generated-circle', n, n + 1, :build, '{}', 'stay:' || n,"
        " :unit, 0, 0, 1, 1 FROM generate_series(1, :count) n"
    ), {"person": PERSON, "build": build, "unit": UNIT, "count": count})


async def _searched_stays(conn) -> int:
    return await conn.scalar(sa.text(
        "SELECT count(*) FROM graph_search WHERE table_name = 'presence_stays'"
    ))


async def test_episode_build_switch_holds_bounded_locks(scenario):
    async with scenario.engine.begin() as conn:
        build = await _build(conn, "building")
        await _stays(conn, build, STAYS)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE rollup_build SET status = 'current' WHERE id = :build"
        ), {"build": build})
        held = await conn.scalar(sa.text(_ADVISORY))
        searched = await _searched_stays(conn)
    assert held <= 1
    assert searched == STAYS


async def test_rollup_switch_retires_episodes_under_bounded_locks(scenario):
    async with scenario.engine.begin() as conn:
        previous = await _build(conn, "building")
        await _stays(conn, previous, STAYS)
        await conn.execute(sa.text(
            "UPDATE rollup_build SET status = 'current' WHERE id = :build"
        ), {"build": previous})
        assert await _searched_stays(conn) == STAYS
        empty = await _build(conn, "building")
    held: list[int] = []

    def count(conn, _cursor, statement, *_):
        if not statement.startswith(_ADVISORY):
            held.append(conn.exec_driver_sql(_ADVISORY).scalar_one())

    event.listen(scenario.engine.sync_engine, "after_cursor_execute", count)
    try:
        await SqlRollupStore(scenario.engine).switch_build(build_id=empty)
    finally:
        event.remove(scenario.engine.sync_engine, "after_cursor_execute", count)
    async with scenario.engine.connect() as conn:
        retired = await conn.scalar(sa.text(
            "SELECT count(*) FROM presence_stays WHERE build_id = :build AND state = 'tombstoned'"
        ), {"build": previous})
        searched = await _searched_stays(conn)
    # The hold and the one aggregate-revocation lock; a lock per stay would be 500 more.
    assert max(held) <= 2
    assert (retired, searched) == (STAYS, 0)


def _dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def test_a_forget_and_a_bulk_hold_both_commit(scenario, clean_pg_url):
    # A forget hides its claim (search refresh: the hold's shared side) before it
    # inserts its request; a bulk hold starting in between must not deadlock it.
    await scenario.claim("forgotten-claim", identities=[PERSON])
    outcome: dict[str, object] = {}
    connected = threading.Event()

    def bulk_hold() -> None:
        with psycopg.connect(_dsn(clean_pg_url)) as conn:
            outcome["pid"] = conn.info.backend_pid
            connected.set()
            try:
                conn.execute("SELECT nora_graph_visibility_hold()")
                conn.commit()
                outcome["hold"] = "committed"
            except psycopg.errors.DeadlockDetected:
                outcome["hold"] = "deadlock"

    holder = threading.Thread(target=bulk_hold)

    def pause(conn, _cursor, statement, *_):
        if not statement.startswith("INSERT INTO forget_request") or holder.is_alive():
            return
        outcome["shared"] = conn.exec_driver_sql(
            "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid()"
            " AND locktype = 'advisory' AND mode = 'ShareLock'"
        ).scalar_one()
        holder.start()
        assert connected.wait(10)
        with psycopg.connect(_dsn(clean_pg_url), autocommit=True) as watch:
            deadline = time.monotonic() + 10
            while not watch.execute(
                "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s AND NOT granted)",
                (outcome["pid"],),
            ).fetchone()[0]:
                assert time.monotonic() < deadline, "the bulk hold never waited"
                time.sleep(0.01)

    event.listen(scenario.engine.sync_engine, "before_cursor_execute", pause)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
    try:
        await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten-claim",), at=AT)
        outcome["forget"] = "committed"
    except sa.exc.DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "40P01":
            raise
        outcome["forget"] = "deadlock"
    finally:
        event.remove(scenario.engine.sync_engine, "before_cursor_execute", pause)
        holder.join(10)
    assert outcome["shared"] == 1
    assert (outcome["forget"], outcome["hold"]) == ("committed", "committed")
