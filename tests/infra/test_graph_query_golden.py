"""Parity for a deterministic audience subgraph from the pre-engine reader."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.memory import wire
from nora.memory.adapters.query_engine_find import SPARE
from nora.memory.adapters.query_engine_rows import (
    ROUTE_UNIT,
    ROUTED,
    live_route_statement,
    read_live_structure,
)
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.retrieval_store import SqlRetrieval, _EngineRetrieval
from nora.memory.domain.query_engine import (
    EXACT_VECTOR_SCOPE_ROWS,
    GraphReadBudget,
    GraphReadTime,
    GraphStop,
)
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.policy import Conversation
from tests.fixtures.graph_query_measurements import _statement_count
from tests.fixtures.graph_query_provenance import graph_query_provenance as graph_query_provenance
from tests.fixtures.graph_query_shapes import cluster_foreground_vectors, seed_ann_probe
from tests.fixtures.graph_query_vector_probe import (
    _measure_vector_plan,
    assert_vector_confirmation_equal,
)
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    claim_values,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario
_EXPECTED = Path(__file__).parent.parent / "fixtures" / "graph-query-audience-golden.json"

pytestmark = pytest.mark.usefixtures("graph_query_provenance")


def _public_result(result):
    return {
        "status": result.status,
        "limits": list(result.limits),
        "cause": result.cause,
        "new_count": result.new_count,
        "rows": [{
            "id": row.graph_id, "kind": row.kind, "basis": row.basis, "state": row.state,
            "distance": row.distance, "already_shown": row.already_shown,
            "edges": [[edge.type, edge.source, edge.target] for edge in row.edges],
            "evidence": [[handle.graph_id, handle.deleted_source] for handle in row.evidence],
            "content": row.content,
        } for row in result.rows],
    }


async def _seed_audience(scenario):
    await scenario.item("generated-message", "Synthetic observed evidence")
    await scenario.claim("generated-prior")
    await scenario.graph.revise(CLAIM, claim_values(
        "generated-revision", replaces="generated-prior", content={"text": "Synthetic revision"},
    ))
    await scenario.entity("generated-topic", name="Synthetic topic", origin_room=ROOM)
    await scenario.claim("generated-private", exposure="operator")
    await write_edge(scenario, "generated-revision", "generated-message", "cites")
    await write_edge(scenario, "generated-revision", "generated-topic", "about")
    await scenario.item("generated-dm", "Synthetic private evidence", room=DM, dm=True,
                        person=OTHER)
    await scenario.claim("generated-dm-claim", origin_room=f"signal:{DM}",
                         lineage=Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json())
    await write_edge(scenario, "generated-dm-claim", "generated-dm", "cites")
    await scenario.social("generated-opted-out", OTHER)
    await scenario.social("generated-opted-in", PERSON)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))


async def _audience_readings(scenario):
    service = scenario.service()
    readings = {}
    for label, anchors, bounds in (
        ("exact-revision", ("generated-prior", "generated-private"), BOUNDS),
        ("visible-evidence", ("generated-revision", "generated-private"),
         replace(BOUNDS, depth=0)),
    ):
        result = await service.retrieve(
            READ, RetrievalAnchors(graph_ids=anchors), bounds, now=AT,
            already_shown=frozenset({"generated-message"}),
        )
        readings[label] = _public_result(result)
    readings.update(await _scope_readings(scenario))
    return readings


async def _scope_readings(scenario):
    service = scenario.service()
    cases = (
        ("direct-room", ReadingRoom("signal", DM), ("generated-dm",), BOUNDS),
        ("shared-room", READ, ("generated-dm", "generated-dm-claim"), BOUNDS),
        ("social-opt-out", READ, ("generated-opted-out", "generated-opted-in"), BOUNDS),
        ("other-room-empty", READ, ("generated-dm", "generated-private"), BOUNDS),
        ("successor-outside-window", READ, ("generated-prior",),
         replace(BOUNDS, until=AT - timedelta(seconds=1))),
    )
    return {
        label: _public_result(await service.retrieve(room, RetrievalAnchors(ids), bounds, now=AT))
        for label, room, ids, bounds in cases
    }


async def test_graph_query_audience_golden_parity(scenario, record_property):
    await _seed_audience(scenario)
    result = await _audience_readings(scenario)
    record_property("graph_query_audience_golden", json.dumps(result))
    assert result == json.loads(_EXPECTED.read_text())
    with patch.object(SqlGraphRead, "reuse_retrieval_work", lambda _: None):
        assert result == await _audience_readings(scenario)


def test_cached_live_route_template_compiles_like_fresh_for_all_routes():
    routes = ROUTED
    cached = live_route_statement(frozenset(routes))
    fresh = live_route_statement.__wrapped__(frozenset(routes))
    assert cached is live_route_statement(frozenset(routes)) and cached is not fresh
    assert cached._generate_cache_key().key == fresh._generate_cache_key().key
    for route in routes:
        selector = REGISTRY.c.table_name == route
        first, second = (
            statement.where(selector).compile(dialect=postgresql.dialect())
            for statement in (cached, fresh)
        )
        for unit in (UNIT, "generated-other-unit"):
            values = {ROUTE_UNIT.key: unit}
            assert str(first) == str(second), route
            assert first.construct_params(values) == second.construct_params(values), route
    assert routes and len(set(routes)) == len(routes)


async def test_shared_live_route_template_keeps_concurrent_units_separate(scenario):
    other_room, other_unit = "generated-other-room", "generated-other-unit"
    conversation = Conversation(
        "signal", frozenset({other_room}), frozenset({PERSON}), primary_id=other_room,
        unit=other_unit,
    )
    scenario.policy = replace(
        scenario.policy,
        conversations=(*scenario.policy.conversations, conversation),
        _by_id={**scenario.policy._by_id, ("signal", other_room): conversation},
    )
    key = "generated-shared-graph-key"
    await scenario.item(key, "Generated first unit evidence")
    await scenario.graph.create(CLAIM, claim_values(
        key, unit=other_unit, origin_room=other_room,
        content={"text": "Generated second unit evidence"},
    ))
    reader = scenario.service()._reader
    assert isinstance(reader, SqlRetrieval)

    async def read_text(room):
        async with reader.open_retrieval(room, frozenset(), None, BOUNDS, AT) as read:
            row, = await read.load({key: 0}, frozenset())
        return str(row.content)

    first, second = "Generated first unit evidence", "Generated second unit evidence"
    first_warm = await read_text(READ)
    assert first in first_warm
    warm_cache = live_route_statement.cache_info()
    sibling = replace(READ, conversation_id=other_room, expected_unit=other_unit)
    a, b = await asyncio.gather(read_text(READ), read_text(sibling))
    assert first in a and second not in a
    assert second in b and first not in b
    current_cache = live_route_statement.cache_info()
    assert current_cache.currsize == warm_cache.currsize and current_cache.hits > warm_cache.hits


async def test_a_read_sends_only_the_projections_of_the_kinds_it_opens(scenario):
    keys = [f"generated-sent-{n}" for n in range(6)]
    for key in keys:
        await scenario.item(key)
    sent: list[str] = []

    def _statement(_conn, _cursor, statement, *_):
        if "content_hash" in statement:
            sent.append(statement)

    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", _statement)
    async with scenario.engine.connect() as conn:
        for some in (keys[:1], keys[:4], keys):
            routes, versions = await read_live_structure(conn, UNIT, tuple(some))
            assert set(routes) == set(versions) == set(some)
        assert await read_live_structure(conn, UNIT, ("generated-never-registered",)) == ({}, {})
    assert len(sent) == 3 and len(set(sent)) == 1, "one text, however many ids are asked"
    assert "messages" in sent[0] and "graph_exchange" not in sent[0]


async def test_warm_live_route_template_honours_a_forget_between_reads(scenario):
    key = "generated-forgotten-route"
    await scenario.item(key)
    reader = scenario.service()._reader
    assert isinstance(reader, SqlRetrieval)
    intake = wire.memory_intake(scenario.engine, _registration())
    args = READ, frozenset(), None, BOUNDS, AT
    async with reader.open_retrieval(*args) as read:
        assert (await read.resolve_exact_seeds((key,))).ids == (key,)
    warmed = live_route_statement.cache_info()
    await intake.forget(unit=UNIT, author=PERSON, targets=(key,), at=AT)
    async with reader.open_retrieval(*args) as read:
        current = await read.resolve_exact_seeds((key,))
    assert current.ids == () and current.reasons == (), current
    assert live_route_statement.cache_info().hits > warmed.hits


async def test_approximate_vector_confirms_ranked_golden_candidates_until_slots_fill(
    scenario, record_property,
):
    await _seed_audience(scenario)
    vector = [1.0, *([0.0] * 2047)]
    eligible = [1.0, 0.003, *([0.0] * 2046)]
    total = EXACT_VECTOR_SCOPE_ROWS + 20
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
        exchanges = dict((await conn.execute(sa.select(
            EDGE.c.dst_id, EDGE.c.src_id,
        ).where(
            EDGE.c.writer == "SqlExchanges", EDGE.c.type == "cites",
            EDGE.c.dst_id.in_(("generated-dm", "generated-message")), EDGE.c.state == "live",
        ))).all())
        search_keys = {}
        for key, embedding in (("generated-dm", vector), ("generated-message", eligible)):
            search_key = exchanges[key]
            search_keys[key] = search_key
            written = await conn.scalar(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == search_key,
            ).values(embedding=embedding, embedding_model="fixture-model").returning(
                GRAPH_SEARCH.c.graph_id,
            ))
            assert written == search_key
        # Drawn from two rooms: the search's one room column holds the first alone.
        both = [["message", None, f"signal:{ROOM}"], ["message", None, f"signal:{OTHER_ROOM}"]]
        for table in (GRAPH_EXCHANGE, GRAPH_SEARCH):
            await conn.execute(sa.update(table).where(
                table.c.unit == UNIT, table.c.graph_id == exchanges["generated-dm"],
            ).values(origin_room=ROOM, lineage=both, **(
                {"lineage_room": f"signal:{ROOM}"} if table is GRAPH_SEARCH else {})))
        await seed_ann_probe(conn, UNIT, nearer=0, total=total, embeddings=False)
        await cluster_foreground_vectors(conn, UNIT, total=total)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    graph = wire.graph_query_engine(scenario.engine, access, lineage)
    budget = GraphReadBudget(20, 128, 20, 1, 12)
    async with graph.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        with (
            patch.object(read, "_open_by", wraps=read._open_by) as confirm,
            _statement_count(scenario.engine) as statements,
        ):
            result = await read.vector(vector, "fixture-model")
        opened = tuple(key for call in confirm.await_args_list for key in call.args[1])
        plan = await _measure_vector_plan(read, statements)
        record_property("golden_vector_confirmation", json.dumps(plan | {"confirmed_ids": opened}))
        assert "idx_graph_search_embedding_256" in plan["indexes"], plan
        assert result.status == "ok"
        assert tuple(row.graph_id for row in result.values) == (search_keys["generated-message"],)
        # The closest row passes SQL's shortlist filter but fails full audience
        # admission. Its denial consumes no slot, and only a few to spare are opened.
        assert opened[:2] == (search_keys["generated-dm"], search_keys["generated-message"])
        assert len(opened) <= budget.rows + 1 + SPARE
        await assert_vector_confirmation_equal(read, result, vector, "fixture-model")


async def test_graph_lexical_audience_golden_agrees_with_pre_engine_search(scenario):
    query = "zebra quartz harmonica needle"
    for index in range(144):
        filler = "zebra quartz harmonica ordinary filler" if index == 0 else (
            "ordinary synthetic filler note"
        )
        await scenario.item(
            f"golden-lexical-filler:{index}", filler,
            at=AT - timedelta(days=2) + timedelta(minutes=11 * index),
        )
    await scenario.item("golden-late-lexical", query)
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
        late = await conn.scalar(sa.select(EDGE.c.src_id).where(
            EDGE.c.writer == "SqlExchanges", EDGE.c.type == "cites",
            EDGE.c.dst_id == "golden-late-lexical", EDGE.c.state == "live",
        ))
        assert late is not None
    # All rows here are public in the same unit. The pre-engine text seed
    # selects across that scope by pg_trgm similarity, before limiting, and finds the same row.
    async with scenario.engine.connect() as conn:
        golden = tuple(await conn.scalars(sa.text("""
            SELECT graph_id FROM graph_search
            WHERE unit=:unit AND occurred_at < :at AND text % :query
            ORDER BY similarity(text, :query) DESC, graph_id LIMIT 1
        """), {"unit": UNIT, "query": query, "at": AT}))
        later = await conn.scalar(sa.text("""
            SELECT count(*) FROM graph_search WHERE unit=:unit AND occurred_at < :at
        """), {"unit": UNIT, "at": AT})
    assert len(golden) == 1 and golden[0] != late and later > 128
    service = scenario.service()
    result = await service.retrieve(READ, RetrievalAnchors(query=query), BOUNDS, now=AT)
    assert result.status == "ok"
    assert tuple(row.graph_id for row in result.rows) == (
        late, *golden, "golden-late-lexical", "golden-lexical-filler:0",
    )


async def test_retention_tombstones_project_only_deleted_source_identity(scenario):
    subject, citation = "retained-claim", "retained-citation"
    await scenario.claim(subject, occurred_at=AT, origin_room="signal:private",
                         content={"text": "sentinel payload"},
                         exposure="operator")
    await scenario.claim(citation)
    await write_edge(scenario, citation, subject, "cites")
    await scenario.graph.tombstone(CLAIM, row_id=subject, unit=UNIT, content_hash="test-digest")
    reader = scenario.service()._reader
    assert isinstance(reader, SqlRetrieval)
    budget = GraphReadBudget(4, 4, 4, 4, 10)
    async with reader._engine.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        result = await read.open_rows((subject,), projection="structure")
        linked = await read.edges((citation,), ("cites",))
    assert result.status == "ok" and len(result.values) == 1
    row, = result.values
    assert (row.graph_id, row.kind, row.unit, row.event_time, row.deleted_source) == (
        subject, "claim", UNIT, AT, True,
    )
    assert (row.source, row.image, row.asserted_at, row.origin_room, row.exposure,
            row.replaces, row.edge, row.pointer) == ("", None, None, None, None, None, None, None)
    assert row.content_hash == "test-digest"
    assert linked.status == "ok" and any(
        edge.edge is not None and edge.edge.target == subject for edge in linked.values
    )


async def test_retrieval_reuse_is_admitted_and_dies_with_snapshot(scenario):
    item, retained, denied = "snapshot-item", "snapshot-retained", "snapshot-denied"
    await scenario.item(item)
    await scenario.claim(retained)
    await scenario.item(denied, exposure="operator")
    await write_edge(scenario, retained, item, "cites")
    await write_edge(scenario, retained, denied, "cites")
    reader = scenario.service()._reader
    assert isinstance(reader, SqlRetrieval)
    args = READ, frozenset(), None, BOUNDS, AT
    async with reader._engine.request_snapshot():
        snapshot = sa.select(sa.cast(sa.func.pg_current_snapshot(), sa.Text))
        budget = GraphReadBudget(32, 128, 128, 32, 12)
        async with reader._engine.open_audience(
            READ, frozenset(), GraphReadTime(AT), budget,
        ) as prelude:
            prelude_conn = prelude._conn
            prelude_snapshot = await prelude_conn.scalar(snapshot)
        async with reader.open_retrieval(*args) as graph:
            assert isinstance(graph, _EngineRetrieval)
            first = graph._read
            assert await first._conn.get_isolation_level() == "REPEATABLE READ"
            assert await first._conn.scalar(sa.text("SHOW transaction_read_only")) == "on"
            held = await first._conn.scalar(snapshot)
            assert first._conn is prelude_conn and held == prelude_snapshot
            before = await graph.resolve_exact_seeds((item, retained, denied))
            assert before.ids == (item, retained)
            walk = await graph.walk_frontier((retained,), frozenset())
            assert walk[retained].ids == (item,)
            reuse = first._reuse
            assert reuse is not None and item in reuse.structure and denied not in reuse.structure
            assert f"edge:cites:{retained}:{denied}" not in reuse.structure
            assert reuse.edges((retained,), (), first._budget.rows) is not None

            async with scenario.engine.begin() as conn:
                await conn.execute(sa.insert(REGISTRY).values(id="snapshot-forget", unit=UNIT,
                                                              kind="item"))
                await conn.execute(sa.insert(FORGET_REQUEST).values(
                    graph_id="snapshot-forget", unit=UNIT, author=PERSON, targets=[item],
                    delete_now=False, asserted_at=AT,
                ))
            assert await first._conn.scalar(snapshot) == held
            assert [row.graph_id for row in (await first.open_rows((item,))).values] == [item]
        assert first._reuse is None

        async with reader.open_retrieval(*args) as graph:
            assert isinstance(graph, _EngineRetrieval)
            assert graph._read._reuse is not reuse
            assert (await graph.resolve_exact_seeds((item, retained, denied))).ids == (retained,)
            assert (await graph.walk_frontier((retained,), frozenset()))[retained].ids == ()
            [row] = await graph.load({retained: 0}, frozenset())
            assert not row.evidence


async def test_retrieval_reuse_preserves_edge_caps_and_unavailable(scenario):
    root = "bounded-root"
    await scenario.claim(root)
    keys = tuple(f"bounded-item:{i:02d}" for i in range(33))
    for key in keys:
        await scenario.item(key)
        await write_edge(scenario, root, key, "cites")
    bounds = replace(BOUNDS, rows=2)
    reader = scenario.service()._reader
    args = READ, frozenset(), None, bounds, AT
    async with reader.open_retrieval(*args) as graph:
        assert isinstance(graph, _EngineRetrieval)
        read = graph._read
        reuse = read._reuse
        assert reuse is not None
        complete = await read.edge_batch((keys[0],))
        assert complete[0].status == "ok"
        assert reuse.edges((keys[0],), (), read._budget.rows) == complete
        bounded = await read.edge_batch((root,))
        assert bounded[0].stop == GraphStop("edges", "edges")
        assert reuse.edges((root,), (), read._budget.rows) is None
        assert (await read.edge_batch((root,))) == bounded
        read._deadline = 0
        expired_edge = await read.edge_batch((keys[0],))
        expired_structure = await read.open_rows((keys[0],), projection="structure")
        assert (expired_edge[0].status, expired_edge[0].cause) == (
            "unavailable", "statement_timeout",
        )
        assert (expired_structure.status, expired_structure.cause) == (
            "unavailable", "statement_timeout",
        )
    closed = await read.edge_batch((keys[0],))
    assert closed[0].status == "unavailable" and closed[0].cause == "snapshot_closed"

    with patch.object(SqlGraphRead, "reuse_retrieval_work", lambda _: None):
        async with reader.open_retrieval(*args) as graph:
            assert isinstance(graph, _EngineRetrieval)
            uncached = graph._read
            assert await uncached.edge_batch((keys[0],)) == complete
            assert await uncached.edge_batch((root,)) == bounded
            uncached._deadline = 0
            assert await uncached.edge_batch((keys[0],)) == expired_edge
            assert await uncached.open_rows((keys[0],), projection="structure") == expired_structure
        assert await uncached.edge_batch((keys[0],)) == closed
