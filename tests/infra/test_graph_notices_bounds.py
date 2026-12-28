"""What one write of claims, intentions or lines publishes is bounded, no writer passes by it, and
many open streams decide a pass with one question each, through Postgres and the real stream.

The world is the threads world (`test_graph_threads`). Rows of the large transactions are written
in one statement, as an import writes them; the pass is the real admission of fifty claims.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]  # asyncpg ships no type stubs
import sqlalchemy as sa

from nora.app.api import LIVE_CHANGE_TIMINGS
from nora.domain.api import Caller, CallerKind
from nora.domain.changes import CHANGES_CHANNEL, NOTIFY_PAYLOAD_LIMIT, ChangeFeed
from nora.infra.sql.changes import ChangeListener
from nora.infra.sql.engine import listen_dsn
from nora.infra.sql.migrations.versions import __path__ as _versions
from nora.memory import HoldingChangeAudience
from nora.web.v1 import ChangeHub
from nora.web.v1.changes import ChangeStream
from tests.infra.test_graph_notices_pg import CONTENT, _claim, _said
from tests.infra.test_graph_notices_pg import live as live
from tests.infra.test_graph_threads import A, B, _Graph
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_live_changes_pg import _Heard
from tests.infra.test_retrieval_scope import ROOM, UNIT

ROOT = Path(__file__).resolve().parents[2]
#: Every table whose rows are claims, intentions or their lines, found by the kind they hold,
#: and the tables whose writes forget one.
_KIND_TABLES = """
    SELECT conrelid::regclass::text FROM pg_constraint
     WHERE contype = 'c'
       AND pg_get_constraintdef(oid) ~ '\\(kind = ''(claim|intention|edge)''::text\\)'
"""
_FORGETTING = ("forget_request", "graph_claim_revocation")
_PUBLISHING = {"insert": 4, "delete": 8, "update": 16}  # pg_trigger.tgtype event bits
_BYPASS = re.compile(r"session_replication_role|DISABLE TRIGGER|\bTRUNCATE\s+(TABLE\s+)?(ONLY\s+)?"
                     r"(claim|intention|edge|graph_claim_revocation|forget_request)\b", re.I)
#: Writers that switch triggers off, each only on a disposable eval clone, where no door listens.
_EVAL_CLONES = ("nora/subject/saved_state.py", "nora/subject/sandbox_trial.py")


async def _untriggered(conn: Any) -> set[tuple[str, str]]:
    """Each (table, event) of the census with no enabled `graph_notices_<event>` trigger."""
    tables = {row[0] for row in await conn.execute(sa.text(_KIND_TABLES))} | set(_FORGETTING)
    found = {(row[0], row[1]): (row[2], row[3]) for row in await conn.execute(sa.text("""
        SELECT tgrelid::regclass::text, tgname, tgenabled::text, tgtype FROM pg_trigger
         WHERE tgname LIKE 'graph_notices_%'
    """))}
    missing = set()
    for table in tables:
        for event, bit in _PUBLISHING.items():
            enabled, kind = found.get((table, f"graph_notices_{event}"), ("D", 0))
            # Enabled on origin, statement level (bit 1 clear), after (bit 2 clear), this event.
            if enabled != "O" or kind & 1 or kind & 2 or not kind & bit:
                missing.add((table, event))
    return missing


# --- done when 4 -------------------------------------------------------------


async def test_every_writer_of_a_claim_an_intention_or_a_line_publishes(live: Any) -> None:
    async with live.engine.connect() as conn:
        tables = {row[0] for row in await conn.execute(sa.text(_KIND_TABLES))}
        assert {"claim", "intention", "edge"} <= tables
        assert await _untriggered(conn) == set()
    async with live.engine.connect() as conn:  # rolled back: the schema is shared
        # A new table of claims, or a trigger switched off, turns this red.
        await conn.execute(sa.text(
            "CREATE TABLE fixture_claims (kind text CHECK (kind = 'claim'))"))
        await conn.execute(sa.text("ALTER TABLE intention DISABLE TRIGGER graph_notices_update"))
        assert await _untriggered(conn) == {
            ("fixture_claims", event) for event in _PUBLISHING} | {("intention", "update")}
        await conn.rollback()
    # No code of Nora's writes past a trigger, switching them off or emptying a table whole,
    # except on an eval clone it refuses to touch anywhere else.
    sources = [p for p in (ROOT / "nora").rglob("*.py") if Path(_versions[0]) not in p.parents]
    sources += list((ROOT / "scripts").rglob("*.py"))
    bypassing = {str(p.relative_to(ROOT)) for p in sources
                 if _BYPASS.search(p.read_text(encoding="utf-8"))}
    assert bypassing == set(_EVAL_CLONES)
    assert all("is_disposable_clone(" in (ROOT / path).read_text(encoding="utf-8")
               for path in _EVAL_CLONES)


# --- done when 5 -------------------------------------------------------------


_REGISTER = """
    INSERT INTO registry (id, unit, kind, table_name)
    SELECT :p || g, :u, 'claim', 'claim' FROM generate_series(1, :n) g
"""
#: `n` claims, alike or each read from its own speaker; the last is a shared situation when
#: `situation` is set, and each sits in a room of its own when `rooms` is.
_CLAIMS = """
        INSERT INTO claim (id, unit, kind, basis, reasoning, confidence, part, content, state,
                           writer, exposure, origin_room, lineage, identities)
        SELECT :p || g, :u, 'claim', 'inferred', 'told', 'high',
               CASE WHEN CAST(:situation AS boolean) AND g = :n THEN 'situation'
                    ELSE CAST(:part AS text) END,
               jsonb_build_object('text', 'Generated ' || g), 'live', 'fixture', 'external',
               r.room, CASE WHEN CAST(:d AS boolean) THEN jsonb_build_array(
                   jsonb_build_array('message', 'fixture-speaker-' || g, r.room))
                   ELSE '[]'::jsonb END,
               CASE WHEN CAST(:situation AS boolean) AND g = :n THEN '{}'
                    ELSE CAST(:ids AS text[]) END
          FROM generate_series(1, :n) g,
               LATERAL (SELECT CASE WHEN CAST(:rooms AS boolean)
                                    THEN 'signal:fixture-room-' || g
                                    ELSE CAST(:room AS text) END AS room) r
"""


def _params(prefix: str, count: int, *, distinct: bool, part: str = "situation",
            ids: tuple[str, ...] = (), situation: bool = False, rooms: bool = False,
            ) -> dict[str, Any]:
    return {"p": prefix, "u": UNIT, "n": count, "room": f"signal:{ROOM}", "d": distinct,
            "part": part, "ids": list(ids), "situation": situation, "rooms": rooms}


@asynccontextmanager
async def _without_row_triggers(conn: Any) -> AsyncIterator[None]:
    """Claims' own row triggers off in this transaction: at 10,000 rows they take minutes."""
    names = ("graph_claim_revocation_insert", "graph_search_sync", "nora_row_history")
    for name in names:
        await conn.execute(sa.text(f"ALTER TABLE claim DISABLE TRIGGER {name}"))
    yield
    for name in names:
        await conn.execute(sa.text(f"ALTER TABLE claim ENABLE TRIGGER {name}"))


async def _bulk(conn: Any, prefix: str, count: int, *, distinct: bool, **shape: Any) -> None:
    """`count` claims in one statement (`_CLAIMS`)."""
    params = _params(prefix, count, distinct=distinct, **shape)
    await conn.execute(sa.text(_REGISTER), params)
    if count < 1000:
        await conn.execute(sa.text(_CLAIMS), params)
        return
    async with _without_row_triggers(conn):
        await conn.execute(sa.text(_CLAIMS), params)


def _keys(payloads: list[str], kind: str | None = None) -> list[str]:
    return [key for payload in payloads for key in json.loads(payload)["scope"][1:]
            if json.loads(payload).get("kind") == kind]


@asynccontextmanager
async def _payloads(url: str) -> AsyncIterator[list[str]]:
    """Every payload published while open, read raw from its own listening connection."""
    heard: list[str] = []
    conn = await asyncpg.connect(listen_dsn(url))
    await conn.add_listener(CHANGES_CHANNEL, lambda *args: heard.append(args[-1]))
    try:
        yield heard
    finally:
        await conn.close()


async def _trigger_time(engine: Any, prefix: str, count: int) -> float:
    """Seconds the notice trigger took over rows that share no input, by Postgres's explain."""
    params = _params(prefix, count, distinct=True)
    async with engine.begin() as conn:
        await conn.execute(sa.text(_REGISTER), params)
        async with _without_row_triggers(conn):
            plan = [row[0] for row in await conn.execute(
                sa.text(f"EXPLAIN ANALYZE {_CLAIMS}"), params)]
    (line,) = [line for line in plan if line.startswith("Trigger graph_notices_insert:")]
    return float(line.split("time=")[1].split()[0]) / 1000


async def test_a_transaction_of_ten_thousand_rows_sends_bounded_payloads_and_one_notice(
    live: Any, clean_pg_url: str,
) -> None:
    task, ada = await live.stream(A)
    async with _payloads(clean_pg_url) as heard:
        async with live.engine.begin() as conn:
            await _bulk(conn, "claim:alike-", 10_000, distinct=False)
        assert await asyncio.wait_for(ada.get(), 15) == CONTENT
        async with live.engine.begin() as conn:
            await _bulk(conn, "claim:apart-", 10_000, distinct=True)
            for index in range(20):  # past the transaction's bound
                await _bulk(conn, f"claim:more-{index}-", 2, distinct=True)
        await live.settle()
    heard[:] = [payload for payload in heard if UNIT in payload]  # not the settling marker
    alike, apart = heard[0], heard[1:]
    assert len(json.loads(alike)["scope"]) == 2  # a unit and the one input all rows share
    assert 1 <= len(apart) <= 16
    assert all(len(payload.encode()) < NOTIFY_PAYLOAD_LIMIT for payload in heard)
    assert len(json.loads(apart[0])["scope"]) > 2
    assert await asyncio.wait_for(ada.get(), 15) == CONTENT
    # One write's payloads may straddle two decisions; each still says the same one thing.
    assert ada.qsize() <= 1 and not task.done()
    assert all(ada.get_nowait() == CONTENT for _ in range(ada.qsize()))

    # The cost follows the rows: five times the rows is five times the time, twenty-five if each
    # row read the others. A ratio, because the seconds are the machine's.
    spent = {count: min([await _trigger_time(live.engine, f"claim:t{count}-{run}-", count)
                         for run in range(3)]) for count in (2_000, 10_000)}
    print("the notice trigger took " + ", ".join(
        f"{seconds * 1000:.1f} ms over {count} rows" for count, seconds in spent.items()))
    assert spent[10_000] < 12 * spent[2_000]


# --- what fits (round 1) -----------------------------------------------------


async def test_one_visible_row_beside_hundreds_hidden_in_one_statement_is_told(
    live: Any, clean_pg_url: str,
) -> None:
    task, ada = await live.stream(A)
    async with _payloads(clean_pg_url) as heard:
        async with live.engine.begin() as conn:  # B's facts sort first, Ada's situation last
            await _bulk(conn, "claim:beside-", 501, distinct=True, part="fact", ids=(B,),
                        situation=True)
        assert await asyncio.wait_for(ada.get(), 15) == CONTENT
    keys = _keys(heard)
    print(f"501 rows in one statement: {len(heard)} payloads, {len(keys)} keys, "
          f"{max(len(k) for k in keys)} bytes the longest key")
    assert len(keys) == 501 and len(heard) <= 16 and not task.done()


async def test_a_loss_of_three_hundred_rooms_reaches_every_room(
    live: Any, clean_pg_url: str,
) -> None:
    async with live.engine.begin() as conn:
        await _bulk(conn, "claim:rooms-", 300, distinct=False, rooms=True)
    async with _payloads(clean_pg_url) as heard:
        async with live.engine.begin() as conn:
            await conn.execute(sa.text("UPDATE claim SET state = 'hidden' WHERE id LIKE :p"),
                               {"p": "claim:rooms-%"})
        await live.settle()
    rooms = {json.loads(key)[0][3] for key in _keys(heard, "access_changed")}
    assert len(rooms) == 300


async def test_only_a_new_payload_spends_the_transaction_and_a_loss_is_never_crowded_out(
    live: Any, clean_pg_url: str,
) -> None:
    async with live.engine.begin() as conn:
        await _bulk(conn, "claim:hide-", 1, distinct=False)
    async with _payloads(clean_pg_url) as heard:
        async with live.engine.begin() as conn:
            for index in range(30):  # equal payloads: one costs the budget
                await _bulk(conn, f"claim:same-{index}-", 1, distinct=False)
            await _bulk(conn, "claim:other-", 1, distinct=False, part="fact", ids=(A,))
            for index in range(20):  # content past its budget
                await _bulk(conn, f"claim:many-{index}-", 1, distinct=False,
                            ids=(f"fixture-{index}",))
            await conn.execute(sa.text("UPDATE claim SET state = 'hidden' WHERE id = :id"),
                               {"id": "claim:hide-1"})
        await live.settle()
    content = [payload for payload in heard
               if UNIT in payload and "kind" not in json.loads(payload)]
    assert any('\\"fact\\"' in payload for payload in content)
    assert len(content) == 16 and len(_keys(heard, "access_changed")) == 1


# --- done when 6 -------------------------------------------------------------


class _Counted:
    """The real audience, asked for twenty people through A and B, counting each question and
    how many scopes are minted at once."""

    def __init__(self, graph: _Graph) -> None:
        self.graph, self.questions, self.at_once, self.most = graph, 0, 0, 0
        self.unanswered = 0
        self.real = HoldingChangeAudience(self, graph.ask)

    @asynccontextmanager
    async def open_member(self, *args: Any) -> AsyncIterator[Any]:
        self.at_once += 1
        self.most = max(self.most, self.at_once)
        try:
            async with self.graph.engine.open_member(*args) as read:
                yield read
        finally:
            self.at_once -= 1

    async def reach(self, person_id: str) -> Any:
        self.questions += 1
        self.unanswered += 1
        try:
            return await self.real.reach(A if int(person_id[1:]) % 2 == 0 else B)
        finally:
            self.unanswered -= 1

    async def quiet(self, span: float) -> None:
        """Return once `span` seconds passed with every question answered and none asked."""
        while True:
            answered, before = not self.unanswered, self.questions
            await asyncio.sleep(span)
            if answered and self.questions == before:
                return


async def test_a_pass_of_fifty_rows_asks_each_of_a_hundred_streams_once(
    world: Any, clean_pg_url: str,
) -> None:
    graph = _Graph(world.scenario)
    audience = _Counted(graph)
    # The door's own decision interval; checks and keep-alives are kept out of the count.
    timings = replace(LIVE_CHANGE_TIMINGS, keepalive=1000.0, check=300.0, check_timeout=20.0,
                      life=1000.0, per_person=5, total=100)
    hub = ChangeHub({ChangeFeed.HOLDINGS: audience}, timings)
    heard = _Heard(hub)
    listener = ChangeListener(listen_dsn(clean_pg_url), heard, health_interval=0.5,
                              health_timeout=60.0, backoff=(0.05,))
    await listener.start()
    tasks, queues = [], []
    try:
        for index in range(100):
            caller = Caller(kind=CallerKind.PERSON, person_id=f"p{index % 20:02d}",
                            session_id=f"sess-{index}")
            stream = await hub.open(caller, lambda caller=caller: caller)
            assert isinstance(stream, ChangeStream)
            sent: asyncio.Queue[bytes] = asyncio.Queue()
            tasks.append(asyncio.get_running_loop().create_task(stream.run(sent.put)))
            queues.append(sent)
        said = await _said(world)
        proposals = [_claim(f"Generated situation {index}", (said,)) for index in range(50)]
        audience.questions, graph.calls = 0, 0
        started = time.perf_counter()
        result = await world.services.admission.admit(
            proposals, world.context(ROOM, wake=True), frozenset({said}))
        written = time.perf_counter() - started
        assert len(result.outcomes) == 50
        frames = await asyncio.wait_for(asyncio.gather(*(q.get() for q in queues)), 60)
        told = time.perf_counter() - started
        # A later decision's answers may come after every stream was told by an earlier one.
        await asyncio.wait_for(audience.quiet(timings.decide * 3), 60)
        assert all(frame == CONTENT for frame in frames)
        # Admission commits each row on its own, so the pass spans this many decision points.
        points = math.ceil(written / timings.decide) + 1
        print(f"100 streams, 20 people, 50 rows over {written:.3f}s ({points} decision points):"
              f" {audience.questions} questions, {graph.calls} access answers,"
              f" {audience.most} scopes at once, every stream told {told:.3f}s after the pass"
              f" began")
        assert audience.questions <= 100 * points  # one a stream and decision, none per row
        # Scopes are minted a few at a time, so the streams never take the pool from a turn.
        assert audience.most < world.scenario.engine.sync_engine.pool.size()
        for queue in queues:  # a pass over two decision points may tell a stream twice
            while not queue.empty():
                assert queue.get_nowait() == CONTENT
        # A row only Ada's streams may see: nobody else's stream asks anything.
        audience.questions = 0
        started = time.perf_counter()
        about = _claim("Generated fact about A", (said,), part="fact", identities=(A,))
        await world.admit(about, ROOM, (said,), wake=True)
        mine = [queue for index, queue in enumerate(queues) if index % 2 == 0]
        assert all(frame == CONTENT for frame in await asyncio.wait_for(
            asyncio.gather(*(queue.get() for queue in mine)), 60))
        told = time.perf_counter() - started
        await asyncio.wait_for(audience.quiet(timings.decide * 3), 60)
        print(f"one row only A sees: {audience.questions} questions, A's 50 streams told "
              f"{told:.3f}s after the write began")
        assert audience.questions == 50  # one a stream of A, one commit
        assert all(queue.empty() for queue in queues[1::2])  # B's streams heard nothing
        assert not any(task.done() for task in tasks)
    finally:
        await hub.shutdown()
        await listener.close()
        await asyncio.gather(*tasks, return_exceptions=True)
