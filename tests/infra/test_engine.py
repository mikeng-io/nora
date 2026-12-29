"""The engine over `postgresql+asyncpg://…`.

The read/write engine writes, and the read-only control-plane engine is refused
a write by the SERVER — not by a caller keeping a promise.
"""

from __future__ import annotations

import asyncio

import asyncpg
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import (
    create_readonly_sql_engine,
    create_sql_engine,
    one_piece_of_work,
)


async def test_the_readwrite_engine_can_write(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE t (id bigint)"))
            await conn.execute(sa.text("INSERT INTO t VALUES (1)"))
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text("SELECT id FROM t")) == 1
    finally:
        await engine.dispose()


async def test_a_refused_write_does_not_list_the_values_it_carried(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE t (words text CHECK (words = 'a'))"))
        with pytest.raises(DBAPIError) as refused:
            async with engine.begin() as conn:
                await conn.execute(sa.text("INSERT INTO t VALUES (:words)"), {"words": "b" * 40})
    finally:
        await engine.dispose()
    assert "[parameters:" not in str(refused.value)


# The ts→BigInteger guard is
# tests/test_migration.py::test_a_signal_magnitude_timestamp_round_trips_through_the_store,
# which inserts 1785950108283 through the MIGRATED `messages` table — reverting
# the baseline's column to Integer turns it red. A local `CREATE TABLE t (ts
# bigint)` here would prove only that Postgres knows what bigint is (decorative),
# so it is not repeated.


async def test_the_readonly_engine_reads(clean_pg_url):
    write = create_sql_engine(clean_pg_url)
    try:
        async with write.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE t (id bigint)"))
            await conn.execute(sa.text("INSERT INTO t VALUES (7)"))
    finally:
        await write.dispose()

    ro = create_readonly_sql_engine(clean_pg_url)
    try:
        async with ro.connect() as conn:
            assert await conn.scalar(sa.text("SELECT id FROM t")) == 7
    finally:
        await ro.dispose()


async def test_the_readonly_engine_refuses_a_write_at_the_server(clean_pg_url):
    """`default_transaction_read_only=on` is enforced by Postgres, so an INSERT
    raises `ReadOnlySqlTransaction` ("cannot execute … in a read-only
    transaction") — the driver-enforced replacement for SQLite's `mode=ro`. A
    read-only guarantee the caller merely promised would not fail here."""
    write = create_sql_engine(clean_pg_url)
    try:
        async with write.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE t (id bigint)"))
    finally:
        await write.dispose()

    ro = create_readonly_sql_engine(clean_pg_url)
    try:
        with pytest.raises(DBAPIError, match=r"read-only transaction"):
            async with ro.begin() as conn:
                await conn.execute(sa.text("INSERT INTO t VALUES (1)"))
    finally:
        await ro.dispose()


async def test_no_connection_compiles_a_query_before_running_it(clean_pg_url):
    """Compiling one large graph read took longer than the read's whole time limit."""
    engines = (create_sql_engine(clean_pg_url), create_readonly_sql_engine(clean_pg_url),
               create_sql_engine(clean_pg_url, session_settings={"application_name": "own"}))
    try:
        for engine in engines:
            async with engine.connect() as conn:
                assert await conn.scalar(sa.text("SHOW jit")) == "off"
        async with engines[2].connect() as conn:
            assert await conn.scalar(sa.text("SHOW application_name")) == "own"
    finally:
        for engine in engines:
            await engine.dispose()


_BY_NAME = sa.text("SELECT count(*) FROM pg_stat_activity WHERE application_name = :name "
                   "AND datname = current_database()")
_END = sa.text("SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
               "WHERE application_name = :name AND datname = current_database()")


async def _open_connections(observer, name: str) -> int:
    """What the server lists under `name`, asked again while a closed one is still leaving."""
    async with asyncio.timeout(5):
        while True:
            async with observer.connect() as conn:
                found = int(await conn.scalar(_BY_NAME, {"name": name}))
            if not found:
                return 0
            if name.startswith("kept"):
                return found


async def test_an_engine_keeps_its_connections_when_nothing_is_said(clean_pg_url):
    observer = create_sql_engine(clean_pg_url)
    engine = create_sql_engine(clean_pg_url, session_settings={"application_name": "kept_a"})
    try:
        pids = set()
        for _ in range(2):
            async with engine.connect() as conn:
                pids.add(await conn.scalar(sa.text("SELECT pg_backend_pid()")))
        assert len(pids) == 1
        assert await _open_connections(observer, "kept_a") == 1
        assert (engine.pool.size(), engine.pool._max_overflow) == (5, 10)
    finally:
        await engine.dispose()
        await observer.dispose()


async def test_connections_not_kept_leave_none_open_and_still_serve_parallel_work(clean_pg_url):
    """Forty tasks at once finish within the pool's own limit of 15, and then none is open."""
    observer = create_sql_engine(clean_pg_url)
    engine = create_sql_engine(clean_pg_url, keep_connections=False,
                               session_settings={"application_name": "closed_a"})

    async def work() -> int:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SELECT pg_sleep(0.02)"))
            return int(await conn.scalar(_BY_NAME, {"name": "closed_a"}))

    try:
        seen = await asyncio.gather(*(work() for _ in range(40)))
        assert 1 < max(seen) <= 15
        assert await _open_connections(observer, "closed_a") == 0
    finally:
        await engine.dispose()
        await observer.dispose()


async def test_a_piece_of_work_uses_its_connection_again_and_the_last_one_to_end_closes_it(
    clean_pg_url,
):
    observer = create_sql_engine(clean_pg_url)
    engine = create_sql_engine(clean_pg_url, keep_connections=False,
                               session_settings={"application_name": "closed_c"})

    async def used() -> int:
        async with engine.connect() as conn:
            return int(await conn.scalar(sa.text("SELECT pg_backend_pid()")))

    async def held() -> int:
        async with observer.connect() as conn:
            return int(await conn.scalar(_BY_NAME, {"name": "closed_c"}))

    try:
        async with one_piece_of_work(engine):
            first = await used()
            with pytest.raises(LookupError):
                async with one_piece_of_work(engine):  # another call, which fails and ends sooner
                    assert await used() == first
                    raise LookupError
            assert (await used(), await held()) == (first, 1)
        assert await _open_connections(observer, "closed_c") == 0
        assert await used() != first  # and outside any piece each use closes its own again
        assert await _open_connections(observer, "closed_c") == 0
    finally:
        await engine.dispose()
        await observer.dispose()


@pytest.mark.parametrize("open_already", [True, False], ids=["in use", "still connecting"])
async def test_a_connection_used_across_the_end_of_a_piece_is_closed_by_the_next(
    clean_pg_url, open_already,
):
    observer = create_sql_engine(clean_pg_url)
    engine = create_sql_engine(clean_pg_url, keep_connections=False, pool_size=1,
                               session_settings={"application_name": "closed_d"})
    connecting, go_on = asyncio.Event(), asyncio.Event()

    async def connect(*args, **settings):
        connecting.set()
        await go_on.wait()
        return await asyncpg.connect(*args, **settings)

    @sa.event.listens_for(engine.sync_engine, "do_connect")
    def held(_dialect, _record, _args, settings):
        settings["async_creator_fn"] = connect

    async def outside(returned: asyncio.Event) -> None:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1"))
            taken.set()
            await returned.wait()

    taken, returned, pool = asyncio.Event(), asyncio.Event(), engine.pool
    try:
        async with one_piece_of_work(engine):
            using = asyncio.create_task(outside(returned))
            await connecting.wait()
            if open_already:
                go_on.set()
                await taken.wait()
        async with one_piece_of_work(engine):
            go_on.set()
            await taken.wait()
            async with observer.connect() as conn:  # the pool's limit is one, across both
                waiting = asyncio.create_task(outside(returned))
                await asyncio.sleep(0.2)  # what must not happen is given the time to happen
                assert await conn.scalar(_BY_NAME, {"name": "closed_d"}) == 1
            returned.set()
            await asyncio.gather(using, waiting)
        assert engine.pool is pool and pool.checkedout() == 0
        assert await _open_connections(observer, "closed_d") == 0
    finally:
        await engine.dispose()
        await observer.dispose()


async def test_a_piece_cancelled_while_it_closes_leaves_nothing_open(clean_pg_url):
    observer = create_sql_engine(clean_pg_url)
    engine = create_sql_engine(clean_pg_url, keep_connections=False,
                               session_settings={"application_name": "closed_e"})
    ending = asyncio.Event()

    async def piece() -> None:
        async with one_piece_of_work(engine):
            async with engine.connect() as first, engine.connect() as second:
                for conn in (first, second):
                    await conn.execute(sa.text("SELECT 1"))
            ending.set()

    try:
        under_way = asyncio.create_task(piece())
        await ending.wait()
        under_way.cancel()
        with pytest.raises(asyncio.CancelledError):
            await under_way
        assert await _open_connections(observer, "closed_e") == 0
    finally:
        await engine.dispose()
        await observer.dispose()


async def test_a_return_cancelled_while_it_closes_gives_its_place_back(clean_pg_url):
    observer = create_sql_engine(clean_pg_url)
    engine = create_sql_engine(clean_pg_url, keep_connections=False, pool_size=1, pool_timeout=60,
                               session_settings={"application_name": "closed_f"})
    closing, go_on = asyncio.Event(), asyncio.Event()

    class SlowToClose(asyncpg.Connection):
        async def close(self, **how):
            closing.set()
            await go_on.wait()
            await super().close(**how)

    @sa.event.listens_for(engine.sync_engine, "do_connect")
    def slow(_dialect, _record, _args, settings):
        settings["connection_class"] = SlowToClose

    try:
        conn = await engine.connect()
        await conn.execute(sa.text("SELECT 1"))
        returning = asyncio.create_task(conn.close())
        await asyncio.wait_for(closing.wait(), 5)
        returning.cancel()
        with pytest.raises(asyncio.CancelledError):
            await returning
        assert engine.pool.checkedout() == 0
        assert await _open_connections(observer, "closed_f") == 0
        go_on.set()
        async with engine.connect() as conn:  # the pool's one place is there to be taken
            assert await conn.scalar(sa.text("SELECT 1")) == 1
    finally:
        go_on.set()
        await engine.dispose()
        await observer.dispose()


async def test_a_connection_the_server_ended_does_not_fail_the_next_use(clean_pg_url):
    """The kept engine is the control: it hands the ended connection out once, then recovers."""
    observer = create_sql_engine(clean_pg_url, autocommit=True)
    closed = create_sql_engine(clean_pg_url, keep_connections=False,
                               session_settings={"application_name": "closed_b"})
    kept = create_sql_engine(clean_pg_url, session_settings={"application_name": "kept_b"})

    async def use(engine) -> int:
        async with engine.connect() as conn:
            return int(await conn.scalar(sa.text("SELECT 1")))

    try:
        for engine, name in ((closed, "closed_b"), (kept, "kept_b")):
            assert await use(engine) == 1
            async with observer.connect() as conn:
                await conn.execute(_END, {"name": name})
        assert await use(closed) == 1
        with pytest.raises(DBAPIError):
            await use(kept)
        assert await use(kept) == 1
    finally:
        for engine in (closed, kept, observer):
            await engine.dispose()


async def test_a_lock_held_on_one_connection_holds_while_work_runs_on_others(clean_pg_url):
    """The platform queue's advisory lock, with connections not kept, between two processes."""
    engine = create_sql_engine(clean_pg_url, keep_connections=False)
    other = create_sql_engine(clean_pg_url, keep_connections=False)
    store, peer = SqlBridgeStore(engine), SqlBridgeStore(other)
    key = ("generated", "signal", "generated-room")
    try:
        async with store.advisory_lock(*key) as held:
            assert held
            for _ in range(3):
                async with engine.begin() as conn:
                    await conn.execute(sa.text("SELECT 1"))
            async with peer.advisory_lock(*key) as taken:
                assert not taken
        async with peer.advisory_lock(*key) as taken:
            assert taken
    finally:
        await engine.dispose()
        await other.dispose()
