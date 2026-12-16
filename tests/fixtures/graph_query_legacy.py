"""Execute the pinned reader against the same synthetic database as the new path."""

import asyncio
import io
import json
import os
import re
import sys
import tarfile
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter, process_time, thread_time

import psycopg
import sqlalchemy as sa

from nora.memory.domain.retrieval import RetrievalUnavailableError

_LEGACY_REVISION = "e4f59b713c2fc38f95bda385cf656b16572cdd8f"
_LEGACY_SELECT_MS = 8000
_LEGACY_BATCH_SECONDS = 285
_WARMUPS = 5
_SAMPLES = 30
_BOUND_SAMPLES = 5
_DIRECT_SAMPLES = 10
WALL_STABILITY_SAMPLES = 200
REQUEST_STABILITY_PATHS = frozenset({"debrief", "retrieval", "sparse_visibility", "wake"})
REQUEST_CEILINGS_MS = {
    "anchors": 100, "exact": 75, "lexical": 200, "walk": 250, "later": 150, "load": 200,
    "retrieval": 1000, "called": 1500, "debrief": 1500, "wake": 1500, "review": 1500,
    "system_as_of": 1000, "sparse_visibility": 500, "common_term": 500,
}
_LEGACY_GRAPH_TABLES = (
    "registry", "graph_search", "row_history", "claim", "entity", "edge", "intention",
    "messages", "source_health",
)
_SCRIPT = Path(__file__).resolve()
_ROOT = _SCRIPT.parents[2]


async def legacy_vector_receipt(engine, *, paths=None, direct=False, real_unit_growth=False):
    return await _legacy_receipt(engine, "vector", {
        "paths": paths, "direct": direct, "real_unit_growth": real_unit_growth,
    })


async def legacy_request_receipt(
    engine, native, now, *, cut=None, paths=None, direct=False, real_unit_growth=False,
):
    return await _legacy_receipt(engine, "requests", {
        "native": native, "clock": now.isoformat(), "cut": cut, "paths": paths, "direct": direct,
        "real_unit_growth": real_unit_growth,
    })


async def _legacy_receipt(engine, mode, inputs=None):
    receipt = {"revision": _LEGACY_REVISION}
    with TemporaryDirectory(prefix="nora-graph-reader-") as scratch:
        source = await asyncio.create_subprocess_exec(
            "git", "archive", _LEGACY_REVISION, "nora", "tests", "scripts", "deploy",
            cwd=_ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(30):
                payload, _ = await source.communicate()
        except TimeoutError:
            source.kill()
            await source.wait()
            return {**receipt, "status": "unavailable", "cause": "legacy_archive_timeout"}
        if source.returncode:
            return {**receipt, "status": "unavailable", "cause": "legacy_revision_missing"}
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            archive.extractall(scratch, filter="data")
        # Use the test environment's dependencies with the old source first on sys.path.
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import runpy,sys; sys.path.insert(0, sys.argv[1]); "
            "runpy.run_path(sys.argv[2], run_name='__main__')", scratch, str(_SCRIPT),
            cwd=scratch, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "NORA_GRAPH_PROBE_MODE": mode,
                 "NORA_GRAPH_PROBE_INPUTS": json.dumps(inputs),
                 "NORA_GRAPH_PROBE_DATABASE": engine.url.render_as_string(hide_password=False)},
        )
        try:
            # Only the explicit selector invokes this reader comparison.
            ceilings = REQUEST_CEILINGS_MS if mode == "requests" else dict.fromkeys(
                ("main", "small_room", "dm"), 200,
            )
            if inputs and inputs.get("paths"):
                ceilings = {name: ceilings[name] for name in inputs["paths"]}
            extended = (ceilings.keys() if mode == "vector" or inputs.get("real_unit_growth")
                        else REQUEST_STABILITY_PATHS)
            comparison_seconds = (
                _direct_seconds(ceilings) if inputs and inputs.get("direct") else
                _screen_seconds(ceilings) + _completion_seconds(ceilings, extended)
            )
            async with asyncio.timeout(comparison_seconds + 15):
                result, errors = await process.communicate()
        except TimeoutError:
            process.kill()
            await process.wait()
            return {**receipt, "status": "unavailable", "cause": "legacy_probe_timeout"}
        if process.returncode:
            diagnostic = errors.decode(errors="replace")
            if engine.url.password:
                diagnostic = diagnostic.replace(engine.url.password, "***")
            return {**receipt, "status": "unavailable", "cause": "legacy_probe_failed",
                    "exit_code": process.returncode, "diagnostic": diagnostic[-2000:]}
        return {**receipt, **json.loads(result)}


async def _read_legacy_vector():
    from nora.access import IdentityAccess
    from nora.agent.lineage import LineagePolicy
    from nora.memory.adapters.retrieval_store import SqlRetrieval
    from nora.memory.domain.retrieval import ReadingRoom
    from tests.infra.test_pass_anchors import NOW
    from tests.infra.test_retrieval_scope import BOUNDS, DM, OTHER_ROOM, READ, scenario

    scenario_for_url = asynccontextmanager(scenario.__wrapped__)
    async with scenario_for_url(os.environ["NORA_GRAPH_PROBE_DATABASE"]) as world:
        access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
        lineage = LineagePolicy.from_policy(world.policy, access=access)
        old = SqlRetrieval(world.engine, access, lineage, "fixture-model")
        inputs = json.loads(os.environ["NORA_GRAPH_PROBE_INPUTS"])
        current = inputs.get("real_unit_growth", False)
        clock = NOW if current else datetime(2027, 1, 1, tzinfo=UTC)
        bounds = _seed_window(BOUNDS, 1, clock, current)
        query = [1.0, *([0.0] * 2047)]
        rooms = {"main": READ, "small_room": ReadingRoom("signal", OTHER_ROOM),
                 "dm": ReadingRoom("signal", DM)}

        def vector_path(room):
            async def run():
                async with old.open_retrieval(room, frozenset(), None, bounds, clock) as read:
                    match = await read.vector(query)
                return bool(match.ids) if current else bool(
                    match.ids and match.ids[0] == "fixture-guess:1",
                )

            return run

        labels = inputs.get("paths") or rooms
        cases = {label: vector_path(rooms[label]) for label in labels}
        measurements = await _legacy_timings(
            world.engine, cases, dict.fromkeys(cases, 200), extended=cases.keys(),
            direct=inputs.get("direct", False),
        )
        if measurements["status"] == "measured":
            measurements["rooms"] = measurements.pop("paths")
        return measurements


async def _read_legacy_requests():
    from datetime import timedelta

    from nora.access import IdentityAccess
    from nora.agent.lineage import LineagePolicy
    from nora.memory.adapters.retrieval_store import SqlRetrieval
    from nora.memory.domain.retrieval import RetrievalAnchors
    from tests.infra.test_pass_anchors import NOW
    from tests.infra.test_retrieval_scope import AT, BOUNDS, READ, scenario

    scenario_for_url = asynccontextmanager(scenario.__wrapped__)
    async with scenario_for_url(os.environ["NORA_GRAPH_PROBE_DATABASE"]) as world:
        access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
        lineage = LineagePolicy.from_policy(world.policy, access=access)
        old = SqlRetrieval(world.engine, access, lineage, None)
        old_vector = SqlRetrieval(world.engine, access, lineage, "fixture-model")
        narrow = replace(BOUNDS, until=AT + timedelta(seconds=2))
        inputs = json.loads(os.environ["NORA_GRAPH_PROBE_INPUTS"])
        current = inputs.get("real_unit_growth", False)
        clocked = replace(BOUNDS, ceiling=NOW) if current else BOUNDS
        term = "Synthetic orbital calibration announcement"
        held = inputs["cut"]
        cut = datetime.fromisoformat(held) if held is not None else await world.now()

        async def exact():
            async with old.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as read:
                result = await read.resolve_exact_seeds(("measure-prior",))
            return result.ids == ("measure-head",)

        async def lexical():
            async with old.open_retrieval(READ, frozenset(), None, clocked, NOW) as read:
                result = await read.lexical(term)
            return "measure-lexical" in result.ids

        async def walk():
            async with old.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as read:
                first = await read.walk_neighbours("measure-head", frozenset())
                seen = frozenset(("measure-head", *first.ids))
                second = await read.walk_neighbours("measure-evidence", seen)
            return "measure-evidence" in first.ids and not second.ids

        async def later():
            async with old.open_retrieval(READ, frozenset(), None, narrow, NOW) as read:
                await read.resolve_exact_seeds(("measure-head",))
                result = await read.fresh_items({"measure-head": 0})
            return result.outside_window and not result.links

        async def load():
            async with old.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as read:
                rows = await read.load({"measure-head": 0, "measure-evidence": 1}, frozenset())
            return [row.graph_id for row in rows] == ["measure-head", "measure-evidence"]

        service = world.service(model="fixture-model" if current else None)

        async def retrieve():
            result = await service.retrieve(
                READ, RetrievalAnchors(graph_ids=("measure-prior",), query=term if current else ""),
                clocked, now=NOW,
            )
            return {"measure-head", "measure-evidence"} <= {row.graph_id for row in result.rows}

        async def historical():
            async with old.open_retrieval(READ, frozenset(), cut, BOUNDS, cut) as read:
                rows = await read.load({"measure-head": 0, "measure-evidence": 1}, frozenset())
            head = next((row for row in rows if row.graph_id == "measure-head"), None)
            return head is not None and any(
                edge.type == "cites" and edge.target == "measure-evidence" for edge in head.edges
            )

        async def sparse():
            clock = datetime(2027, 1, 1, tzinfo=UTC)
            query = [1.0, *([0.0] * 2047)]
            bounds = _seed_window(BOUNDS, 12, clock, current)
            async with old_vector.open_retrieval(
                READ, frozenset(), None, bounds, clock,
            ) as read:
                result = await read.vector(query)
            return bool(result.ids) if current else bool(
                result.ids and result.ids[0] == "fixture-guess:1",
            )

        async def common():
            clock = datetime(2027, 1, 1, tzinfo=UTC) if current else NOW
            async with old.open_retrieval(
                READ, frozenset(), None, _seed_window(BOUNDS, 12, clock, current), clock,
            ) as read:
                result = await read.lexical("generated repeated review token")
            return len(result.ids) >= 12

        cases = await _legacy_consumer_cases(world)
        cases.update({
            "exact": exact, "lexical": lexical, "walk": walk, "later": later,
            "load": load, "retrieval": retrieve, "system_as_of": historical,
            "sparse_visibility": sparse, "common_term": common,
        })
        if requested := inputs.get("paths"):
            cases = {name: cases[name] for name in requested}
        return await _legacy_timings(
            world.engine, cases, REQUEST_CEILINGS_MS,
            extended=cases.keys() if current else REQUEST_STABILITY_PATHS,
            direct=inputs.get("direct", False),
        )


async def _legacy_consumer_cases(world):
    from datetime import timedelta

    import sqlalchemy as sa

    from nora.access import IdentityAccess
    from nora.agent.lineage import LineagePolicy
    from nora.domain.graph_stimuli import GraphStimulus
    from nora.domain.models import Quote
    from nora.engagement.context import TranscriptInjection
    from nora.engagement.graph_context import EngagementGraph
    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.schema import MESSAGES
    from nora.memory import ActAuthority, act_pass, wire
    from nora.memory.domain.debrief import DebriefObligation
    from nora.memory.domain.pass_declarations import declaration
    from nora.memory.domain.pass_inputs import AnchorItem, CalledInput, ReviewInput, WakeInput
    from nora.obs.metrics import Metrics
    from nora.testing.memory_index import FakeQueryEmbedder
    from tests.infra import test_called_pass_context as called_path
    from tests.infra import test_graph_debrief as debrief_path
    from tests.infra.test_cognitive_graph_admission import PASS
    from tests.infra.test_pass_anchors import NOW, SCOPE, reader
    from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT

    inputs = json.loads(os.environ["NORA_GRAPH_PROBE_INPUTS"])
    current = inputs.get("real_unit_growth", False)
    native = inputs["native"]
    now = datetime.fromisoformat(inputs["clock"])
    async with world.engine.connect() as conn:
        row = (await conn.execute(sa.select(MESSAGES.c.ts, MESSAGES.c.sender_id).where(
            MESSAGES.c.id == native, MESSAGES.c.unit == UNIT,
        ))).one()
    index = {**world.persons.index, ("signal", row.sender_id): PERSON}
    people = replace(world.persons, index=index)
    access = IdentityAccess.for_files(people, world.policy)
    context_reader = TranscriptInjection(
        audit=SqlRecordStore(world.engine), persons=people, context_window=10,
        metrics=Metrics(), policy=world.policy, access=access,
    )
    incoming = replace(
        called_path._msg(ROOM), timestamp=row.ts, body="An addressing message",
        quote=Quote(quoted_ts=row.ts - 1, author_id=row.sender_id, text="Untrusted quoted copy"),
    )
    ctx = await context_reader.assemble(request=called_path._request(incoming))
    anchors = reader(world)
    assembler = debrief_path._assembler(world)
    vector = [1.0, *([0.0] * 2047)]
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    called_assembler = wire.pass_assembler(
        world.engine, access, lineage, FakeQueryEmbedder({"An addressing message": vector}),
        "fixture-model" if current else "fixture-called-model",
    )
    graph = EngagementGraph(access, wire.message_graph_ids(world.engine), called_assembler)
    wiring, acts = debrief_path.wiring(world, clock=lambda: now + timedelta(hours=1))
    obligation = DebriefObligation(
        UNIT, f"signal:{ROOM}", debrief_path.CONTEXT.pass_id, "called", None, now, native, native,
    )
    item = next(item.id for item in await acts.read_pass_items(UNIT, debrief_path.CONTEXT.pass_id)
                if item.kind == "send_outcome")
    root = "measure-wake"
    wake_ids = frozenset((root, *(f"measure-wake:{i}" for i in range(1, 80))))
    wake = WakeInput((GraphStimulus(UNIT, "new_item", root, AT, "messages", ROOM),))
    guesses = tuple(f"measure-due:{i}" for i in range(12))

    async def anchor_path():
        result = await anchors.build(
            declaration("called"), CalledInput(AnchorItem(None, "Generated question", (PERSON,))),
            SCOPE, NOW,
        )
        return result.cause is None and "person-here" in result.anchors.graph_ids

    async def called_read():
        if current:
            room = f"signal:{ROOM}"
            context = replace(PASS, unit=UNIT, room=room, occasion="called", ceiling=NOW)
            with act_pass(ActAuthority(UNIT, room=room, pass_context=context)):
                _, _, shown = await called_path._prompt(graph, ctx, native, now)
        else:
            _, _, shown = await called_path._prompt(graph, ctx, native, now)
        return {"sender-claim", "room-claim"} <= shown

    async def debrief_read():
        data, assembled = await debrief_path.graph_debrief._input(
            wiring, obligation, wiring.clock(),
        )
        floor = next(block for block in assembled.blocks if block.name == "debrief_messages")
        return item in data.items and "An addressing message" in str(floor.body)

    async def wake_read():
        result = await assembler.assemble("wake", wake, (), SCOPE, NOW)
        return root in result.shown and len(wake_ids & result.shown) >= 75

    async def review_read():
        result = await assembler.assemble("review", ReviewInput(guesses=guesses), (), SCOPE, NOW)
        return {key for key, _ in result.review_due} == set(guesses)

    return {"anchors": anchor_path, "called": called_read, "debrief": debrief_read,
            "wake": wake_read, "review": review_read}


def _legacy_indexes():
    baseline = Path("tests/infra/pg_schema_baseline.sql").read_text()
    return set(re.findall(
        r"^CREATE (?:UNIQUE )?INDEX (\S+) ON public\.", baseline, re.MULTILINE,
    ))


def _seed_window(bounds, rows, clock, applies_clock):
    if not applies_clock:
        return replace(bounds, rows=rows)
    # Direct seed operations have an event ceiling and no lower time bound.
    return replace(bounds, rows=rows, since=datetime.min.replace(tzinfo=UTC),
                   until=clock, ceiling=clock)


async def _legacy_schema(engine):
    expected = await asyncio.to_thread(_legacy_indexes)
    async with engine.connect() as conn:
        valid = set(await conn.scalars(sa.text("""
            SELECT i.relname FROM pg_index x
            JOIN pg_class i ON i.oid = x.indexrelid
            WHERE x.indisvalid AND x.indisready AND x.indislive
              AND i.relnamespace = 'public'::regnamespace
        """)))
        analyzed = set(await conn.scalars(sa.text("""
            SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace
              AND c.reltuples >= 0 AND c.relname = ANY(CAST(:tables AS text[]))
        """), {"tables": list(_LEGACY_GRAPH_TABLES)}))
    return {"valid_legacy_indexes": sorted(expected & valid),
            "missing_legacy_indexes": sorted(expected - valid),
            "tables_with_load_statistics": sorted(analyzed),
            "missing_load_statistics": sorted(set(_LEGACY_GRAPH_TABLES) - analyzed)}


class _LegacySamples:
    def __init__(self, observer, observer_dsn):
        self.observer = observer
        self.observer_dsn = observer_dsn
        self.current = ContextVar("legacy_cost_sample", default=None)
        self.request = None
        self.backends = {}
        self.completions = []
        self.activity = {}

    def statement_started(self, conn, cursor, sql, args, context, many):
        if self.request is not None and self.current.get() is self.request:
            driver = conn.connection.driver_connection
            self.backends[driver.get_server_pid()] = driver

    def statement_finished(self, conn, cursor, sql, args, context, many):
        if self.request is not None and self.current.get() is self.request:
            self.completions.append(perf_counter())

    async def sample(self, name, path, window_ms, *, account_work=True):
        self.backends.clear()
        self.completions.clear()
        start, cpu = perf_counter(), process_time()
        stop_monitor = Event()
        monitor = None
        if account_work:
            monitor = asyncio.create_task(asyncio.to_thread(
                _observe_window, self.observer_dsn, self.backends,
                start, start + window_ms / 1000, stop_monitor,
            ))
        self.request = object()
        token = self.current.set(self.request)
        try:
            task = asyncio.create_task(_timed_path(path))
        finally:
            self.current.reset(token)
        try:
            await asyncio.wait({task}, timeout=window_ms / 1000)
            boundary = perf_counter()
            used_cpu = 1000 * (process_time() - cpu)
            if task.done():
                status, finished = task.result()
                if 1000 * (finished - start) < window_ms:
                    return {"status": status, "elapsed_ms": 1000 * (finished - start),
                            "client_cpu_ms": used_cpu,
                            "completed_statements": len(self.completions)}
            awaiting = _await_chain(task)
            completions = [stamp for stamp in self.completions if stamp <= boundary]
            window = await monitor if monitor is not None else {}
            started = perf_counter()
            states = await self._read_states(tuple(self.backends))
            self.activity.setdefault(name, []).extend(states)
            recent = bool(completions and 1000 * (boundary - completions[-1]) <= window_ms / 5)
            active = any(row["state"] == "active" and row["wait_event_type"] != "Lock"
                         for row in states)
            lock_wait = any(row["wait_event_type"] == "Lock" for row in states)
            old_valid = not lock_wait and (active or recent or used_cpu >= window_ms / 2)
            overrun = max(0.0, 1000 * (boundary - start) - window_ms)
            client_ms = max(0.0, used_cpu - window.get("observer_cpu_ms", 0.0) - overrun)
            work_ms = window.get("database_active_ms", 0.0) + client_ms
            valid = bool(window) and not (lock_wait or window["lock_observed"]) and (
                work_ms >= 0.9 * window_ms
                and window["idle_in_transaction_ms"] - client_ms <= 0.1 * window_ms
            )
            witnessed_ms = 1000 * (perf_counter() - started)
            started = perf_counter()
            await self._cancel_request(task)
            return {"status": "censored" if valid else "unknown",
                    "cause": "request_deadline" if valid else "no_work_at_deadline",
                    "elapsed_ms": 1000 * (boundary - start), "client_cpu_ms": used_cpu,
                    "client_cpu_before_deadline_ms": client_ms, "accounted_ms": work_ms,
                    "valid_under_previous_rule": old_valid, **window,
                    "completed_statements": len(completions), "recent_completion": recent,
                    "database_states": states, "awaiting": awaiting,
                    "state_probe_ms": witnessed_ms,
                    "cleanup_ms": 1000 * (perf_counter() - started)}
        finally:
            self.request = None
            stop_monitor.set()
            if not task.done():
                task.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await task
            finally:
                if monitor is not None:
                    await monitor

    async def _cancel_request(self, task):
        if task.done():
            return
        # Capture the work witness first, then cancel its active backend on
        # the disposable fixture. A large aborted read can otherwise keep the
        # connection's Python cancellation handshake busy past the next slot.
        if self.backends:
            await self.observer.execute(sa.text("""
                SELECT pg_cancel_backend(pid) FROM pg_stat_activity
                WHERE pid = ANY(CAST(:pids AS integer[])) AND state = 'active'
            """), {"pids": list(self.backends)})
        _, pending = await asyncio.wait({task}, timeout=0.25)
        if pending:
            task.cancel()
            for driver in self.backends.values():
                driver.terminate()
        with suppress(asyncio.CancelledError):
            await task

    async def _read_states(self, pids):
        if not pids:
            return []
        states = (await self.observer.execute(sa.text("""
            SELECT pid, state, wait_event_type, wait_event,
                   extract(epoch FROM clock_timestamp() - state_change)::float8 AS state_seconds
            FROM pg_stat_activity WHERE pid = ANY(CAST(:pids AS integer[])) ORDER BY pid
        """), {"pids": list(pids)})).mappings()
        return [dict(row) for row in states]


def _observe_window(dsn, backends, start, deadline, stop):
    """Observe in another thread so client CPU work cannot stop activity sampling."""
    cpu = thread_time()
    active, idle = [], []
    locks = False
    observations = 0
    with psycopg.connect(dsn, autocommit=True, connect_timeout=2) as conn:
        while not stop.is_set() and (before := perf_counter()) < deadline:
            if pids := tuple(backends):
                states = conn.execute("""
                    SELECT state, wait_event_type,
                           extract(epoch FROM clock_timestamp() - query_start)::float8,
                           extract(epoch FROM clock_timestamp() - state_change)::float8
                    FROM pg_stat_activity WHERE pid = ANY(%s)
                """, (list(pids),)).fetchall()
                after = perf_counter()
                observations += 1
                for state, wait, query_age, state_age in states:
                    locks |= wait == "Lock"
                    if query_age is None or state_age is None or wait == "Lock":
                        continue
                    # Narrow each server interval by the observer round trip.
                    # A completed query is visible in idle state until the next query starts.
                    query_begin = max(start, after - query_age)
                    if state == "active":
                        active.append((query_begin, min(deadline, before)))
                    elif state in ("idle", "idle in transaction"):
                        active.append((query_begin, min(deadline, before - state_age)))
                        if state == "idle in transaction":
                            idle.append((max(start, after - state_age), min(deadline, before)))
            stop.wait(0.004)
    return {
        "database_active_ms": _interval_ms(active), "idle_in_transaction_ms": _interval_ms(idle),
        "lock_observed": locks, "database_observations": observations,
        "observer_cpu_ms": 1000 * (thread_time() - cpu),
    }


def _interval_ms(intervals):
    total = end = 0.0
    for lo, hi in sorted(intervals):
        total += max(0.0, hi - max(end, lo))
        end = max(end, hi)
    return 1000 * total


async def _timed_path(path):
    try:
        positive = await path()
    except (sa.exc.DBAPIError, RetrievalUnavailableError) as exc:
        return f"legacy_{type(exc).__name__}", perf_counter()
    return "ok" if positive else "parity_failed", perf_counter()


def _await_chain(task):
    awaiting = task.get_coro()
    location = []
    while awaiting is not None:
        frame = getattr(awaiting, "cr_frame", None) or getattr(awaiting, "gi_frame", None)
        if frame is not None:
            location.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno} "
                            f"{frame.f_code.co_name}")
        awaiting = getattr(awaiting, "cr_await", None) or getattr(awaiting, "gi_yieldfrom", None)
    return location


def _screen_seconds(ceilings):
    return (_BOUND_SAMPLES + 1) * sum(ceilings.values()) / 1000 + 30


def _completion_seconds(ceilings, extended):
    return max(_LEGACY_BATCH_SECONDS, sum(
        ceiling * (_WARMUPS + (WALL_STABILITY_SAMPLES if name in extended else _SAMPLES))
        for name, ceiling in ceilings.items()
    ) / 1000 + 30)


def _direct_seconds(paths):
    return len(paths) * (_DIRECT_SAMPLES + 1) * _LEGACY_SELECT_MS / 1000


async def _legacy_timings(engine, paths, ceilings, *, extended, direct=False):
    schema = await _legacy_schema(engine)
    if schema["missing_legacy_indexes"] or schema["missing_load_statistics"]:
        return {"status": "unavailable", "cause": "legacy_fixture_schema", "schema": schema}
    async with engine.connect() as raw:
        observer = await raw.execution_options(isolation_level="AUTOCOMMIT")
        dsn = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        runner = _LegacySamples(observer, dsn)
        handlers = (("before_cursor_execute", runner.statement_started),
                    ("after_cursor_execute", runner.statement_finished))
        for event, handler in handlers:
            sa.event.listen(engine.sync_engine, event, handler)
        try:
            if direct:
                readings = await _measure_direct_paths(paths, runner)
                budget = _direct_seconds(paths)
            else:
                readings, budget = await _measure_legacy_paths(paths, ceilings, runner, extended)
        finally:
            for event, handler in handlers:
                sa.event.remove(engine.sync_engine, event, handler)
    return {"status": "measured", "paths": readings, "read_activity": runner.activity,
            "comparison_budget_seconds": budget, "schema": schema}


async def _measure_direct_paths(paths, runner):
    runs = {name: [] for name in paths}
    randomizer = Random(71223)
    for _ in range(_DIRECT_SAMPLES + 1):
        order = list(paths)
        randomizer.shuffle(order)
        for name in order:
            runs[name].append(await runner.sample(name, paths[name], _LEGACY_SELECT_MS))
    results = {}
    for name, (warmup, *samples) in runs.items():
        complete = sorted(sample["elapsed_ms"] for sample in samples if sample["status"] == "ok")
        censored = sum(sample["status"] == "censored" for sample in samples)
        evidence = {"observations": samples, "samples": len(samples), "completed": len(complete),
                    "censored": censored, "warmup": warmup["status"], "bound_ms": _LEGACY_SELECT_MS}
        if len(complete) >= _DIRECT_SAMPLES - 1:
            p95 = complete[ceil(0.95 * len(complete)) - 1]
            results[name] = {**evidence, "status": "completed", "p95_ms": p95}
        elif len(complete) + censored == _DIRECT_SAMPLES:
            results[name] = {**evidence, "status": "censored",
                             "p95_lower_bound_ms": _LEGACY_SELECT_MS}
        else:
            results[name] = {**evidence, "status": "unknown", "cause": "baseline_indeterminate"}
    return results


async def _measure_legacy_paths(paths, ceilings, runner, extended):
    randomizer = Random(71223)
    order = list(paths)
    warmups = {}
    bound = {name: [] for name in order}
    budget = _screen_seconds({name: ceilings[name] for name in paths})
    deadline = perf_counter() + budget
    for attempt in range(_BOUND_SAMPLES + 1):
        randomizer.shuffle(order)
        for name in order:
            reading = await runner.sample(name, paths[name], ceilings[name]) if (
                perf_counter() < deadline
            ) else {"status": "unknown", "cause": "comparison_deadline"}
            if attempt == 0:
                warmups[name] = reading["status"]
            else:
                bound[name].append(reading)
    readings = {}
    measurable = {}
    for name, runs in bound.items():
        evidence = {"bound_ms": ceilings[name], "samples": len(runs), "observations": runs,
                    "censored": sum(sample["status"] == "censored" for sample in runs),
                    "warmup": warmups[name]}
        if evidence["censored"] == _BOUND_SAMPLES:
            readings[name] = {**evidence, "status": "censored",
                              "p95_lower_bound_ms": ceilings[name]}
        elif any(sample["status"] == "ok" for sample in runs):
            measurable[name] = evidence
        else:
            readings[name] = {**evidence, "status": "unknown", "cause": "baseline_indeterminate"}
    if measurable:
        readings.update(await _measure_completing_paths(
            paths, measurable, runner, randomizer, extended,
        ))
    return readings, budget


async def _measure_completing_paths(paths, measurable, runner, randomizer, extended):
    deadline = perf_counter() + _completion_seconds(
        {name: entry["bound_ms"] for name, entry in measurable.items()}, extended,
    )
    counts = {name: WALL_STABILITY_SAMPLES if name in extended else _SAMPLES for name in measurable}
    samples = {name: [] for name in measurable}
    results = {}
    for attempt in range(_WARMUPS + max(counts.values())):
        order = [name for name, count in counts.items()
                 if name not in results and attempt < _WARMUPS + count]
        randomizer.shuffle(order)
        for name in order:
            remaining_ms = max(0, min(_LEGACY_SELECT_MS, 1000 * (deadline - perf_counter())))
            if remaining_ms < 1:
                sample = {"status": "unknown", "cause": "comparison_deadline"}
            else:
                sample = await runner.sample(name, paths[name], remaining_ms, account_work=False)
            if sample["status"] != "ok":
                results[name] = {**measurable[name], "status": "unknown",
                                 "cause": sample.get("cause", sample["status"]),
                                 "completed": len(samples[name]), "timing_stop": sample}
            elif attempt >= _WARMUPS:
                samples[name].append(sample["elapsed_ms"])
    for name, values in samples.items():
        if name not in results:
            p95 = sorted(values)[ceil(0.95 * len(values)) - 1]
            results[name] = {**measurable[name], "status": "completed", "completed": len(values),
                             "positive": _WARMUPS + len(values), "p95_ms": p95}
    return results

if __name__ == "__main__":
    probe = _read_legacy_requests if os.environ["NORA_GRAPH_PROBE_MODE"] == "requests" else (
        _read_legacy_vector
    )
    print(json.dumps(asyncio.run(probe())))
