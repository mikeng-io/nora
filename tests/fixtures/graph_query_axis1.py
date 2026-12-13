"""Issue current requests against a same-unit growth cohort."""

from dataclasses import asdict, replace
from functools import partial

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.memory import ActAuthority, GraphReadBudget, GraphReadTime, act_pass, wire
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS, GraphStop, SeedWindow
from nora.memory.domain.retrieval import RetrievalAnchors
from tests.fixtures.graph_query_cases import request_cases_from_template
from tests.fixtures.graph_query_shapes import COMMON_REVIEW_TERM, REVIEW_PROBE_NOW
from tests.fixtures.graph_query_vector_probe import _ROOMS, _time_vector, time_retrieval_vector
from tests.infra.test_cognitive_graph_admission import PASS
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import BOUNDS, PERSON, READ, ROOM, UNIT

LEXICAL_QUERY = "Synthetic orbital calibration announcement"
_VECTOR = [1.0, *([0.0] * 2047)]
_SEARCH_BUDGET = GraphReadBudget(12, 12, 4, 12, 12, 12)


async def newest_lexical_oracle(engine, query, ceiling, slots, *, since=None):
    async with engine.connect() as conn:
        return tuple(await conn.scalars(sa.text("""
            WITH newest AS MATERIALIZED (
                SELECT graph_id, text, exposure, excluded_identities,
                       coalesce(occurred_at, asserted_at) AS event_time
                  FROM graph_search
                 WHERE unit = :unit AND lineage_room = '' AND table_name IS NOT NULL
                   AND (:ceiling IS NULL OR coalesce(occurred_at, asserted_at) <= :ceiling)
                   AND (:since IS NULL OR coalesce(occurred_at, asserted_at) >= :since)
                 ORDER BY event_time DESC, graph_id
                 LIMIT :budget
            )
            SELECT graph_id FROM newest
            WHERE text % :query AND exposure <> 'operator'
              AND NOT excluded_identities && :audience
            ORDER BY similarity(text, :query) DESC, graph_id LIMIT :slots
        """).bindparams(
            sa.bindparam("ceiling", type_=sa.DateTime(timezone=True)),
            sa.bindparam("since", type_=sa.DateTime(timezone=True)),
            sa.bindparam("audience", type_=sa.ARRAY(sa.Text)),
        ), {
            "unit": UNIT, "query": query, "ceiling": ceiling, "since": since,
            "budget": LEXICAL_SCOPE_ROWS, "slots": slots, "audience": [PERSON],
        }))


def _readers(world):
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    return SqlRetrieval(world.engine, access, lineage, None), wire.graph_query_engine(
        world.engine, access, lineage,
    )


def axis1_consumer_vector_requests(world):
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    retrieval = SqlRetrieval(world.engine, access, lineage, "fixture-model")
    called = declaration("called").bounds(NOW, clock=NOW)
    wake = declaration("wake").bounds(NOW)

    async def vector(bounds):
        result = await time_retrieval_vector(retrieval, _VECTOR, bounds, now=NOW)
        assert result.cause in (None, "vector_candidates"), result
        # Retrieval surfaces outside_window as a partial time-window limit.
        assert result.ids or result.outside_window or result.cause == "vector_candidates", result
        return asdict(result)

    # graph_search uses the active occasion's declaration, which defaults to called.
    return {
        "vector_called_slots": partial(vector, called),
        "vector_wake_slots": partial(vector, wake),
        "vector_search_tool_slots": partial(vector, called),
    }


def axis1_vector_requests(world):
    _, graph = _readers(world)
    bounds = declaration("called").bounds(NOW, clock=NOW)
    time = GraphReadTime(NOW, event_ceiling=NOW,
                         seed_window=SeedWindow(bounds.since, bounds.until))
    return {
        f"vector_{label}": _time_vector(graph, room, candidates=128, time=time)
        for label, room in _ROOMS.items()
    } | axis1_consumer_vector_requests(world)


async def axis1_lexical_case(world, ceiling=NOW, *, above_budget=False):
    adapter, _ = _readers(world)
    bounds = replace(BOUNDS, ceiling=ceiling)
    expected = await newest_lexical_oracle(
        world.engine, LEXICAL_QUERY, ceiling, bounds.rows + 1, since=bounds.since,
    )

    async def lexical():
        async with adapter.open_retrieval(READ, frozenset(), None, bounds, NOW) as read:
            result = await read.lexical(LEXICAL_QUERY)
        assert result.ids == expected, result
        assert result.cause in (None, "lexical_breadth"), result
        if above_budget:
            assert result.cause == "lexical_breadth", result
        return asdict(result)

    return lexical, expected


async def axis1_search_requests(world, cases, *, above_budget=False, check_linked_evidence=True):
    _, engine = _readers(world)
    lexical, _ = await axis1_lexical_case(world, above_budget=above_budget)
    service = world.service(model="fixture-model")
    bounds = declaration("called").bounds(REVIEW_PROBE_NOW, clock=REVIEW_PROBE_NOW)
    time = GraphReadTime(REVIEW_PROBE_NOW, event_ceiling=REVIEW_PROBE_NOW,
                         seed_window=SeedWindow(bounds.since, bounds.until))
    repeated = await newest_lexical_oracle(
        world.engine, COMMON_REVIEW_TERM, time.event_ceiling, _SEARCH_BUDGET.rows,
        since=bounds.since,
    )
    called_room = f"signal:{ROOM}"
    called_pass = replace(PASS, unit=UNIT, room=called_room, occasion="called", ceiling=NOW)

    async def called():
        with act_pass(ActAuthority(UNIT, room=called_room, pass_context=called_pass)):
            await cases["called"]()

    async def retrieve():
        result = await service.retrieve(
            READ, RetrievalAnchors(graph_ids=("measure-prior",), query=LEXICAL_QUERY),
            replace(BOUNDS, ceiling=NOW), now=NOW,
        )
        assert result.status in ("ok", "partial")
        if check_linked_evidence:
            assert {"measure-head", "measure-evidence"} <= {row.graph_id for row in result.rows}
        return {"status": result.status, "cause": result.cause, "limits": result.limits}

    async def sparse():
        async with engine.open_audience(READ, frozenset(), time, _SEARCH_BUDGET) as read:
            result = await read.vector(_VECTOR, "fixture-model")
        assert result.status == "partial" or (
            result.status == "ok" and len(result.values) == _SEARCH_BUDGET.rows
        ), result
        return {"status": result.status, "stop": asdict(result.stop) if result.stop else None}

    async def common():
        async with engine.open_audience(READ, frozenset(), time, _SEARCH_BUDGET) as read:
            result = await read.lexical(COMMON_REVIEW_TERM)
        assert result.status in ("ok", "partial")
        if above_budget:
            assert result.status == "partial" and result.stop == GraphStop("lexical", "breadth")
        assert tuple(row.graph_id for row in result.values) == repeated
        return {"status": result.status, "stop": asdict(result.stop) if result.stop else None}

    return cases | {
        "lexical": lexical,
        "called": called,
        "retrieval": retrieve,
        "sparse_visibility": sparse,
        "common_term": common,
    }


async def axis1_requests_from_template(
    world, foreground, *, above_budget=False, check_called_profiles=True,
    check_linked_evidence=True,
):
    setup, cases = await request_cases_from_template(
        world, foreground, check_called_profiles=check_called_profiles,
    )
    return setup, await axis1_search_requests(
        world, cases, above_budget=above_budget, check_linked_evidence=check_linked_evidence,
    )
