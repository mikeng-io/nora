"""Bounded lexical seeds agree with an exact admitted-scope oracle."""
import asyncio
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.migrations_runner import prepare_graph_query_schema
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.wire import graph_query_engine
from tests.builders import HONG_KONG
from tests.fixtures.graph_query_measurements import (
    _lexical_read_parts,
    _request_work,
)
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_retrieval_scope import AT, READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

QUERY = "zebra quartz harmonica needle"
BUDGET = GraphReadBudget(20, 40, 20, 1, 10)


async def _fill(scenario, count, *, varied=False, spaced=False):
    for first in range(1, count + 1, 300):
        async with scenario.engine.begin() as conn:
            params = {"unit": UNIT, "room": ROOM, "first": first,
                        "last": min(first + 299, count), "at": AT - timedelta(days=2),
                        "varied": varied, "spaced": spaced}
            await conn.execute(sa.text("""
                INSERT INTO registry (id, unit, kind, table_name)
                SELECT 'unmatched-' || n, :unit, 'aggregate', 'graph_exchange'
                FROM generate_series(CAST(:first AS int), CAST(:last AS int)) n
            """), params)
            await conn.execute(sa.text("""
                INSERT INTO graph_exchange (
                    platform, conversation_id, first_ts, first_id, last_ts, last_id,
                    text, members, unit, graph_id, origin_room, occurred_at,
                    valid_from, kind, basis, writer
                ) SELECT 'signal', :room,
                         (extract(epoch FROM CAST(:at AS timestamptz))*1000)::bigint + n,
                         n,
                         (extract(epoch FROM CAST(:at AS timestamptz))*1000)::bigint + n,
                         n,
                         CASE WHEN :varied AND n%3=0 THEN
                             'shared orchard delivery note ' || left(md5(n::text), 5)
                         WHEN :varied THEN 'ordinary synthetic filler ' || md5(n::text)
                         ELSE 'ordinary synthetic filler note' END,
                         ARRAY['synthetic-r1-' || n],
                         :unit, 'unmatched-' || n, :room,
                         CAST(:at AS timestamptz) + CASE WHEN :spaced THEN n ELSE 0 END
                             * interval '1 second',
                         CAST(:at AS timestamptz) + CASE WHEN :spaced THEN n ELSE 0 END
                             * interval '1 second',
                         'aggregate', 'computed', 'fixture'
                FROM generate_series(CAST(:first AS int), CAST(:last AS int)) n
            """), params)


@pytest.mark.parametrize(("case", "fill"), (
    ("rare", 60), ("common", 60), ("none", 60), ("long", 60), ("newest", 60),
    ("oldest", 60), ("denied", 60), ("real-cut", 7654), ("just-under", 12998),
    ("real-bound", 12999), ("just-over", 12999),
))
async def test_lexical_seed_returns_admitted_oracle(scenario, case, fill, record_property):
    await _fill(scenario, fill)
    if case == "common":
        for i in range(5):
            await scenario.exchange(f"common-{i}", QUERY + f" followup {i}",
                                at=AT - timedelta(hours=9))
    if case == "denied":
        # The SQL pushdown permits empty lineage, but full admission rejects
        # this other room's sealed DM exchange despite its higher trigram score.
        denied_lineage = Lineage.of({ROW: (message("signal:denied-direct-room"),)}).to_json()
        await scenario.exchange("denied", QUERY, at=AT - timedelta(days=5), dm=True,
                                room="denied-direct-room", lineage=denied_lineage)
    if case == "just-over":
        await scenario.exchange("too-old", QUERY, at=AT - timedelta(days=5))
    if case != "none":
        body = QUERY + " update" if case in ("denied", "just-over") else QUERY
        stamp = AT - (timedelta(days=3) if case == "oldest" else timedelta(minutes=1))
        await scenario.exchange("admitted", body, at=stamp)
    query = QUERY + " assorted " + " alphabet" * 8 if case == "long" else QUERY
    async with scenario.engine.connect() as conn:
        oracle = (await conn.scalars(sa.text("""
            WITH newest AS MATERIALIZED (
                SELECT graph_id, text FROM graph_search WHERE unit=:unit
                ORDER BY coalesce(occurred_at, asserted_at) DESC, graph_id LIMIT 13000
            )
            SELECT graph_id FROM newest WHERE graph_id <> 'denied' AND text % :query
            ORDER BY similarity(text, :query) DESC, graph_id LIMIT 1
        """), {"unit": UNIT, "query": query})).all()
        footprint = (await conn.execute(sa.text("""
            SELECT count(*), count(*) FILTER (WHERE lineage_room='')
            FROM graph_search WHERE unit=:unit
        """), {"unit": UNIT})).one()
    assert oracle == ([] if case == "none" else ["admitted"])
    assert footprint[1] > BUDGET.candidates
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        zone=HONG_KONG,
    )
    async with engine.open_audience(READ, frozenset(), GraphReadTime(AT), BUDGET) as read:
        result = await read.lexical(query)
    ids = [r.graph_id for r in result.values]
    record_property(case, {"expected": oracle, "actual": ids, "status": result.status,
                           "searchable": footprint[0]})
    assert (ids, result.status) == (oracle, "ok")
    assert result.reasons == (("lexical_breadth",) if case == "just-over" else ())
    if case == "just-over":
        # Her search tool looks as far, and says so too.
        found = await specs(scenario)["graph_search"](query=query)
        assert (found["status"], found["limit"]) == ("ok", "lexical_breadth"), found


async def test_lexical_unscoped_above_budget_is_unavailable(scenario):
    await _fill(scenario, 13001)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        zone=HONG_KONG,
    )
    for open_read in (engine.open_mechanical, engine.open_operator):
        async with open_read(UNIT, GraphReadTime(AT), BUDGET) as read:
            result = await read.lexical(QUERY)
        assert not result.values and result.status == "unavailable"
        assert result.cause == "lexical_all_rooms_index_unavailable"


async def test_lexical_system_time_is_unavailable_without_history_index(scenario):
    await scenario.exchange("current-lexical-only", QUERY)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        zone=HONG_KONG,
    )
    past = GraphReadTime(AT, system_at=AT - timedelta(days=1))
    async with engine.open_audience(READ, frozenset(), past, BUDGET) as read:
        result = await read.lexical(QUERY)
    assert result.status == "unavailable" and result.cause == "history_search_index_unavailable"
    assert not result.values


async def test_lexical_exact_scoring_does_not_rescan_for_absent_room_keys(scenario):
    await _fill(scenario, 7_654, varied=True)
    await scenario.exchange("exact-lexical-control", QUERY)
    async with scenario.engine.begin() as conn:  # As wide as a stored row, which has its vector.
        await conn.execute(sa.text("""
            UPDATE graph_search SET embedding_model = 'fixture-model',
                embedding = array_fill(0.1::real, ARRAY[2048])::halfvec(2048)
        """))
    await asyncio.to_thread(
        prepare_graph_query_schema, scenario.engine.url.render_as_string(hide_password=False),
        reader_indexes=True,
        # A commit not yet on disk keeps its page out of the visibility map, and an index-only
        # plan out of reach; the test server flushes later unless a session asks for it.
        session_settings={"synchronous_commit": "on"},
    )
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        zone=HONG_KONG,
    )

    async def search():
        async with engine.open_audience(READ, frozenset(), GraphReadTime(AT), BUDGET) as read:
            result = await read.lexical(QUERY)
        assert result.status == "ok"
        assert [row.graph_id for row in result.values] == ["exact-lexical-control"]

    work = await _request_work(scenario.engine, {"lexical": search})
    plan, = (plan for plan in work["lexical"]["plans"]
             if "lexical_keys" in plan)
    counted, scored = _lexical_read_parts(plan)
    assert counted <= 7_655 and scored <= 7_655, plan


@pytest.mark.parametrize("query", ["旅行", "旅行 機票"])
async def test_words_inside_a_sentence_without_spaces_are_found(scenario, query):
    await scenario.claim("claim:held", content={"text": "大家下個月去旅行但係未買機票"})
    await scenario.claim("claim:other", content={"text": "今晚食乜嘢好"})
    found = await specs(scenario)["graph_search"](query=query)
    assert found["keys"] == [["claim", "claim:held"]]


@pytest.mark.parametrize(("query", "held", "inside"), (
    ("art", "likes art", "party number"), ("art", "likes art", "smart chart"),
    ("ann", "met Ann, twice", "annual plan"),
    ("party", "尋晚party好開心", "partying again"),
))
async def test_a_word_is_never_found_inside_another(scenario, query, held, inside):
    await scenario.claim("claim:zz-held", content={"text": held})
    for number in range(60):
        await scenario.claim(f"claim:{number}", content={"text": f"{inside} {number}"})
    assert (await specs(scenario)["graph_search"](query=query))["keys"][0] == [
        "claim", "claim:zz-held"]


async def test_the_nearest_rows_that_may_not_be_told_push_none_out(scenario):
    both = Lineage.of({ROW: (message(f"signal:{ROOM}"), message("signal:zz-elsewhere"))})
    for number in range(300):
        await scenario.claim(f"claim:{number}", content={"text": QUERY},
                             origin_room=f"signal:{ROOM}", lineage=both.to_json())
    await scenario.claim("claim:told", content={"text": f"{QUERY} and more"})
    found = await specs(scenario)["graph_search"](query=QUERY)
    assert found["keys"] == [["claim", "claim:told"]]
