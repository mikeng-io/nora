"""Real graph read requests shared by timing and work-budget checks."""

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.graph_stimuli import GraphStimulus
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import _analyze_graph_query_tables, head_revision
from nora.memory import GraphReadBudget, GraphReadTime, wire
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.domain.debrief import DebriefObligation
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import AnchorItem, CalledInput, ReviewInput, WakeInput
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.memory.wire import graph_query_engine
from nora.testing.memory_index import FakeQueryEmbedder
from tests.fixtures.graph_query_shapes import (
    COMMON_REVIEW_TERM,
    REVIEW_PROBE_NOW,
    seed_ann_probe,
    seed_request_history,
)
from tests.fixtures.graph_query_templates import populated_template
from tests.fixtures.graph_query_vector_probe import (
    _remove_vector_index,
    fixture_vector_index_ddl,
    request_templates,
)
from tests.infra import test_called_pass_context as called_path
from tests.infra import test_graph_debrief as debrief_path
from tests.infra.test_pass_anchors import NOW, SCOPE, reader
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    PERSON,
    READ,
    ROOM,
    UNIT,
    claim_values,
    write_edge,
)

_FOREGROUND_RECIPE = Path(__file__).read_text() + Path(called_path.__file__).read_text()


async def request_cases(
    scenario, called, *, vector_seeded=False, cut=None, real_unit_growth=False,
    check_called_profiles=True,
):
    seed = cut is None
    cases = await _timed_consumers(
        scenario, called, seed=seed, real_unit_growth=real_unit_growth,
        check_called_profiles=check_called_profiles,
    )
    cases.update(await _timed_keyed_reads(scenario, cut=cut, real_unit_growth=real_unit_growth))
    cases.update(await _timed_background_passes(scenario, seed=seed))
    cases.update(await _timed_adversarial_searches(
        scenario, vector_seeded=vector_seeded, seed=seed, real_unit_growth=real_unit_growth,
    ))
    return cases


async def request_foreground_templates(scenario, size, *, real_unit_growth=False):
    """Copy the base fixture, then add history after the fixed requests exist."""
    templates = await request_templates(size, multipliers=(1,), real_unit_growth=real_unit_growth)
    if not templates:
        return {}
    base = templates[1]
    recipe = _FOREGROUND_RECIPE + base.digest

    async def foreground(url):
        db = create_sql_engine(url)
        try:
            world = replace(scenario, engine=db)
            setup = await called_path.build_called_context(world, clock=NOW)
            await request_cases(world, setup, vector_seeded=True, real_unit_growth=real_unit_growth)
            await _analyze_graph_query_tables(db, reader_indexes=True)
            return {"called_row": setup[2], "cut": (await world.now()).isoformat(),
                    "real_unit_growth": int(real_unit_growth)}
        finally:
            await db.dispose()

    async def unrelated(url):
        db = create_sql_engine(url)
        try:
            definition = await _remove_vector_index(db)
            await seed_request_history(
                db, UNIT, size, after=1, multiplier=10, vectors=True,
                real_unit_growth=real_unit_growth,
            )
            async with db.begin() as conn:
                await fixture_vector_index_ddl(conn, definition)
            await _analyze_graph_query_tables(db, reader_indexes=True)
        finally:
            await db.dispose()

    layout = "request-fixed-real-unit" if real_unit_growth else "request-fixed"
    one = await populated_template(
        f"{layout}-{size}-1", head_revision(), foreground, base=base, recipe=recipe,
    )
    ten = await populated_template(
        f"{layout}-{size}-10", head_revision(), unrelated, base=one, recipe=one.digest,
    )
    return {1: one, 10: ten}


async def request_cases_from_template(scenario, foreground, *, check_called_profiles=True):
    setup = await called_path.build_called_context(
        scenario, clock=NOW, stored_row=foreground["called_row"],
    )
    cases = await request_cases(
        scenario, setup, vector_seeded=True, cut=datetime.fromisoformat(foreground["cut"]),
        real_unit_growth=bool(foreground.get("real_unit_growth")),
        check_called_profiles=check_called_profiles,
    )
    return setup, cases


async def _timed_consumers(
    scenario, called, *, seed, real_unit_growth=False, check_called_profiles=True,
):
    access, context, native, now = called
    anchor = reader(scenario)
    graph = EngagementGraph(
        access, called_path.message_graph_ids(scenario, access),
        await called_graph_assembler(
            scenario, access, seed=seed,
            model="fixture-model" if real_unit_growth else "fixture-called-model",
        ),
    )
    debrief, acts = debrief_path.wiring(scenario, clock=lambda: now + timedelta(hours=1))
    if seed:
        item = await debrief_path.send(acts)
    else:
        items = await acts.read_pass_items(UNIT, debrief_path.CONTEXT.pass_id)
        item = next(item.id for item in items if item.kind == "send_outcome")
    obligation = DebriefObligation(
        UNIT, f"signal:{ROOM}", debrief_path.CONTEXT.pass_id, "called", None, now, native, native,
    )

    async def anchors():
        result = await anchor.build(
            declaration("called"), CalledInput(AnchorItem(None, "Generated question", (PERSON,))),
            SCOPE, NOW,
        )
        assert result.cause is None and "person-here" in result.anchors.graph_ids

    async def reply():
        _, rendered, shown = await called_path._prompt(graph, context, native, now)
        if check_called_profiles:
            assert {"sender-claim", "room-claim"} <= shown, rendered

    async def floor():
        data, assembled = await debrief_path.graph_debrief._input(
            debrief, obligation, debrief.clock(),
        )
        assert item in data.items and assembled.status != "unavailable"
        messages = next(block for block in assembled.blocks if block.name == "debrief_messages")
        assert "An addressing message" in str(messages.body)

    return {"anchors": anchors, "called": reply, "debrief": floor}


async def called_graph_assembler(scenario, access, *, seed=True, model="fixture-called-model"):
    vector = [1.0, *([0.0] * 2047)]
    if seed:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == "sender-claim",
            ).values(embedding=vector, embedding_model=model))
    embedder = FakeQueryEmbedder({"An addressing message": vector})
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return wire.pass_assembler(scenario.engine, access, lineage, embedder, model)


async def _timed_keyed_reads(scenario, *, cut, real_unit_growth=False):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = graph_query_engine(scenario.engine, access, lineage)
    adapter = SqlRetrieval(scenario.engine, access, lineage, None)
    term = "Synthetic orbital calibration announcement"
    if cut is None:
        await scenario.claim("measure-prior")
        await scenario.graph.revise(CLAIM, claim_values("measure-head", replaces="measure-prior"))
        await scenario.claim("measure-lexical", exposure="external", content={"text": term})
        await scenario.entity("measure-evidence-subject")
        await scenario.item("measure-evidence", at=AT + timedelta(seconds=5))
        await write_edge(scenario, "measure-head", "measure-evidence-subject", "about")
        await write_edge(scenario, "measure-evidence", "measure-evidence-subject", "about")
        await write_edge(scenario, "measure-head", "measure-evidence", "cites")
        cut = await scenario.now()
    service = scenario.service(model="fixture-model" if real_unit_growth else None)
    time = GraphReadTime(NOW)
    history = GraphReadTime(cut, system_at=cut)
    budget = GraphReadBudget(20, 40, 4, 20, 20, 10)

    async def exact():
        async with engine.open_audience(READ, frozenset(), time, budget) as read:
            result = await read.resolve_rows(("measure-prior",))
        assert (result.status, [row.graph_id for row in result.values]) == ("ok", ["measure-head"])

    async def lexical():
        async with adapter.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as part:
            result = await part.lexical(term)
        assert "measure-lexical" in result.ids, result
        if real_unit_growth:
            assert result.cause == "lexical_breadth", result

    async def walk():
        async with adapter.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as part:
            first = await part.walk_frontier(("measure-head",), frozenset())
            assert "measure-evidence" in first["measure-head"].ids
            seen = frozenset(("measure-head", *first["measure-head"].ids))
            second = await part.walk_frontier(("measure-evidence",), seen)
            assert not second["measure-evidence"].ids

    async def later():
        bounds = replace(BOUNDS, until=AT + timedelta(seconds=2))
        async with adapter.open_retrieval(READ, frozenset(), None, bounds, NOW) as part:
            await part.resolve_exact_seeds(("measure-head",))
            result = await part.fresh_items({"measure-head": 0})
        assert result.outside_window and not result.links

    async def load():
        async with adapter.open_retrieval(READ, frozenset(), None, BOUNDS, NOW) as part:
            rows = await part.load({"measure-head": 0, "measure-evidence": 1}, frozenset())
        assert [row.graph_id for row in rows] == ["measure-head", "measure-evidence"]

    async def retrieve():
        result = await service.retrieve(
            READ, RetrievalAnchors(graph_ids=("measure-prior",),
                                   query=term if real_unit_growth else ""),
            BOUNDS, now=NOW,
        )
        assert result.status in ("ok", "partial")
        assert {"measure-head", "measure-evidence"} <= {row.graph_id for row in result.rows}

    async def historical():
        async with engine.open_audience(READ, frozenset(), history, budget) as read:
            head = await read.open_rows(("measure-head",))
            edges = await read.edges(("measure-head",), ("cites",))
        assert head.status == edges.status == "ok"
        assert [row.graph_id for row in head.values] == ["measure-head"]
        assert [row.edge.target for row in edges.values] == ["measure-evidence"]

    return {"exact": exact, "lexical": lexical, "walk": walk, "later": later, "load": load,
            "retrieval": retrieve, "system_as_of": historical}


async def _timed_background_passes(scenario, *, seed):
    assembler = debrief_path._assembler(scenario)
    wake_ids = ("measure-wake", *(f"measure-wake:{index}" for index in range(1, 80)))
    expected_wake = frozenset(wake_ids)
    third_hop = frozenset(wake_ids[31:])
    wake = WakeInput((GraphStimulus(UNIT, "new_item", wake_ids[0], AT, "messages", ROOM),))
    guesses = tuple(f"measure-due:{index}" for index in range(12))
    review_person = "measure-review-person"
    if seed:
        await scenario.item(wake_ids[0])
        for index, key in enumerate(wake_ids[1:], start=1):
            await scenario.claim(key)
            await write_edge(scenario, wake_ids[(index - 1) // 5], key, "cites")
        await scenario.entity(review_person, name="Synthetic review subject",
                              pointer_kind="identity", pointer_ref=OTHER)
        for key in guesses:
            await scenario.claim(key, part="guess", prediction="Synthetic forecast", window_end=AT)
            await write_edge(scenario, key, review_person, "about")

    async def wake_pass():
        result = await assembler.assemble("wake", wake, (), SCOPE, NOW)
        assert result.status in ("ok", "partial") and wake_ids[0] in result.shown
        shown = expected_wake & result.shown
        assert len(shown) >= 75 and third_hop & shown, (len(shown), result.cause, result.shown)

    async def review_pass():
        result = await assembler.assemble("review", ReviewInput(guesses=guesses), (), SCOPE, NOW)
        assert result.status in ("ok", "partial")
        assert {key for key, _ in result.review_due} == set(guesses)

    return {"wake": wake_pass, "review": review_pass}


async def _timed_adversarial_searches(scenario, *, vector_seeded, seed, real_unit_growth=False):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = graph_query_engine(scenario.engine, access, lineage)
    time = GraphReadTime(REVIEW_PROBE_NOW)
    budget = GraphReadBudget(12, 12, 4, 12, 12, 12)
    query = [1.0, *([0.0] * 2047)]
    if seed and not vector_seeded:
        async with scenario.engine.begin() as conn:
            await seed_ann_probe(conn, UNIT, PERSON, diverse=True)
    # Keep the repeated term in the foreground as the unrelated corpus grows.
    # The older, room-local claims precede other cases' indexed anchors.
    if seed:
        for index in range(14):
            await scenario.claim(
                f"measure-common:{index}", exposure="external",
                content={"text": COMMON_REVIEW_TERM}, occurred_at=AT - timedelta(days=1),
            )

    async def sparse():
        async with engine.open_audience(READ, frozenset(), time, budget) as read:
            result = await read.vector(query, "fixture-model")
        if real_unit_growth:
            assert result.status == "partial" or (
                result.status == "ok" and len(result.values) == budget.rows
            ), result
        else:
            assert result.status == "ok" and result.values[0].graph_id == "fixture-guess:1"

    async def common():
        async with engine.open_audience(READ, frozenset(), time, budget) as read:
            result = await read.lexical(COMMON_REVIEW_TERM)
        expected_status = "partial" if real_unit_growth else "ok"
        assert result.status == expected_status and result.values, result

    return {"sparse_visibility": sparse, "common_term": common}
