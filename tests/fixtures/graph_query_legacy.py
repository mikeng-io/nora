"""Execute the pinned reader against the same synthetic database as the new path."""

import asyncio
import io
import json
import os
import sys
import tarfile
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter

_LEGACY_REVISION = "e4f59b713c2fc38f95bda385cf656b16572cdd8f"
_LEGACY_SELECT_MS = 8000
_LEGACY_BATCH_SECONDS = 285
_WARMUPS = 5
_SAMPLES = 30
_SCRIPT = Path(__file__).resolve()
_ROOT = _SCRIPT.parents[2]


async def legacy_vector_receipt(engine):
    return await _legacy_receipt(engine, "vector")


async def legacy_request_receipt(engine, native, now, *, cut=None):
    return await _legacy_receipt(engine, "requests", {
        "native": native, "clock": now.isoformat(), "cut": cut,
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
            async with asyncio.timeout(300):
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
    from tests.infra.test_retrieval_scope import BOUNDS, DM, OTHER_ROOM, READ, scenario

    scenario_for_url = asynccontextmanager(scenario.__wrapped__)
    async with scenario_for_url(os.environ["NORA_GRAPH_PROBE_DATABASE"]) as world:
        access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
        lineage = LineagePolicy.from_policy(world.policy, access=access)
        old = SqlRetrieval(world.engine, access, lineage, "fixture-model")
        clock = datetime(2027, 1, 1, tzinfo=UTC)
        bounds = replace(BOUNDS, rows=1)
        query = [1.0, *([0.0] * 2047)]
        rooms = {"main": READ, "small_room": ReadingRoom("signal", OTHER_ROOM),
                 "dm": ReadingRoom("signal", DM)}

        def vector_path(room):
            async def run():
                async with old.open_retrieval(room, frozenset(), None, bounds, clock) as read:
                    match = await read.vector(query)
                return bool(match.ids and match.ids[0] == "fixture-guess:1")

            return run

        return {"status": "measured", "rooms": await _legacy_timings({
            label: vector_path(room) for label, room in rooms.items()
        })}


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
        held = json.loads(os.environ["NORA_GRAPH_PROBE_INPUTS"])["cut"]
        cut = datetime.fromisoformat(held) if held is not None else await world.now()

        async def exact():
            async with old.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as read:
                result = await read.resolve_exact_seeds(("measure-prior",))
            return result.ids == ("measure-head",)

        async def lexical():
            async with old.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as read:
                result = await read.lexical("Synthetic orbital calibration announcement")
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

        service = world.service()

        async def retrieve():
            result = await service.retrieve(
                READ, RetrievalAnchors(graph_ids=("measure-prior",)), BOUNDS, now=NOW,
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
            async with old_vector.open_retrieval(
                READ, frozenset(), None, replace(BOUNDS, rows=12), clock,
            ) as read:
                result = await read.vector(query)
            return bool(result.ids and result.ids[0] == "fixture-guess:1")

        async def common():
            async with old.open_retrieval(
                READ, frozenset(), None, replace(BOUNDS, rows=12), NOW,
            ) as read:
                result = await read.lexical("generated repeated review token")
            return len(result.ids) >= 12

        cases = await _legacy_consumer_cases(world)
        cases.update({
            "exact": exact, "lexical": lexical, "walk": walk, "later": later,
            "load": load, "retrieval": retrieve, "system_as_of": historical,
            "sparse_visibility": sparse, "common_term": common,
        })
        return {"status": "measured", "paths": await _legacy_timings(cases)}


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
    from nora.memory import wire
    from nora.memory.domain.debrief import DebriefObligation
    from nora.memory.domain.pass_declarations import declaration
    from nora.memory.domain.pass_inputs import AnchorItem, CalledInput, ReviewInput, WakeInput
    from nora.obs.metrics import Metrics
    from nora.testing.memory_index import FakeQueryEmbedder
    from tests.infra import test_called_pass_context as called_path
    from tests.infra import test_graph_debrief as debrief_path
    from tests.infra.test_pass_anchors import NOW, SCOPE, reader
    from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT

    inputs = json.loads(os.environ["NORA_GRAPH_PROBE_INPUTS"])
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
        "fixture-called-model",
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


async def _legacy_timings(paths):
    randomizer = Random(71223)
    order = list(paths)
    samples = {name: [] for name in paths}
    outcomes = {}
    deadline = perf_counter() + _LEGACY_BATCH_SECONDS
    for attempt in range(_WARMUPS + _SAMPLES):
        randomizer.shuffle(order)
        for name in order:
            if name in outcomes:
                continue
            if perf_counter() >= deadline:
                outcomes[name] = _censored(samples[name], "batch_deadline")
                continue
            started = perf_counter()
            try:
                async with asyncio.timeout(_LEGACY_SELECT_MS / 1000):
                    positive = await paths[name]()
            except TimeoutError:
                outcomes[name] = {
                    **_censored(samples[name], "read_deadline", timed_out=attempt >= _WARMUPS),
                    "bound_ms": _LEGACY_SELECT_MS, "positive": attempt,
                }
                continue
            if not positive:
                outcomes[name] = {"status": "parity_failed", "completed": len(samples[name])}
            elif attempt >= _WARMUPS:
                samples[name].append(1000 * (perf_counter() - started))
    return {name: outcomes[name] if name in outcomes else {
        "status": "completed", "completed": len(values), "positive": _WARMUPS + _SAMPLES,
        "p95_ms": sorted(values)[ceil(0.95 * len(values)) - 1],
    } for name, values in samples.items()}


def _censored(samples, reason, *, timed_out=False):
    known = [*samples, _LEGACY_SELECT_MS] if timed_out else samples
    # Two measured lower bounds suffice for the 29th of 30 ordered samples.
    # A timed-out warm-up supplies no bound on that statistic.
    rank_from_tail = _SAMPLES - ceil(0.95 * _SAMPLES) + 1
    worst = sorted(known, reverse=True)
    lower = worst[rank_from_tail - 1] if len(worst) >= rank_from_tail else None
    return {"status": "censored", "cause": reason, "completed": len(samples),
            "p95_lower_bound_ms": lower}


if __name__ == "__main__":
    probe = _read_legacy_requests if os.environ["NORA_GRAPH_PROBE_MODE"] == "requests" else (
        _read_legacy_vector
    )
    print(json.dumps(asyncio.run(probe())))
