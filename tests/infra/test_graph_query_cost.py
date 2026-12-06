"""Portable work bounds for graph readers and their real consumer paths.

Tiny fixtures assert growth in rows and the executed access path at 10x.
They report pages, access families and temporary I/O. This PR uses rows
examined for its same-unit growth gate.
"""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT, GRAPH_REPLAY_RECEIPT
from nora.infra.sql.migrations_runner import _analyze_graph_query_tables, prepare_graph_query_schema
from nora.memory import GraphReadBudget, wire
from nora.memory.adapters.query_engine_replay import ready_page_statement
from nora.memory.adapters.query_engine_review import due_guesses
from nora.memory.adapters.query_engine_search import _permitted_room_keys, lexical_candidates
from nora.memory.adapters.retrieval_store import SqlRetrieval
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.query_engine import (
    EXACT_VECTOR_SCOPE_ROWS,
    LEXICAL_SCOPE_ROWS,
    GraphReadTime,
)
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.testing.memory_index import FakeQueryEmbedder
from tests.fixtures.graph_query_cases import (
    called_graph_assembler,
    request_cases,
    request_cases_from_template,
)
from tests.fixtures.graph_query_growth_pair import request_growth_templates
from tests.fixtures.graph_query_measurements import (
    _assert_portable_plan,
    _assert_request_work_growth,
    _executed_plan,
    _plan_receipt,
    _plan_work,
    _portable_page_comparison,
    _request_growth_receipt,
    _request_work,
    _statement_count,
)
from tests.fixtures.graph_query_provenance import graph_query_provenance as graph_query_provenance
from tests.fixtures.graph_query_shapes import (
    COMMON_REVIEW_TERM,
    DENSE_FIXTURE_ROWS,
    RECALL_MODEL,
    REVIEW_PROBE_NOW,
    _seed_request_messages,
    grow_distinguishable_recall_scope,
    seed_ann_probe,
    seed_distinguishable_recall,
    seed_review_probe,
)
from tests.fixtures.graph_query_vector_probe import (
    measure_retrieval_vector,
    measure_vector,
    vector_growth,
)
from tests.infra import test_called_pass_context as called_path
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import BOUNDS, OTHER_ROOM, PERSON, READ, UNIT
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario
called = called_path.called

pytestmark = pytest.mark.usefixtures("graph_query_provenance")


async def test_called_graph_assembly_statement_budget(scenario, called, record_property):
    access, ctx, row, now = called
    older = "called-old-window-witness"
    await scenario.item(older, "An addressing message", at=now - timedelta(days=181))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == older,
        ).values(embedding=[1.0] + [0.0] * 2047, embedding_model="fixture-called-model"))
    graph = EngagementGraph(
        access, called_path.message_graph_ids(scenario, access),
        await called_graph_assembler(scenario, access),
    )
    with _statement_count(scenario.engine) as statements:
        _, rendered, shown = await called_path._prompt(graph, ctx, row, now)
    assert {"sender-claim", "room-claim"} <= shown
    assert any("embedding_prefix" in sql and "graph_search" in sql for sql, _ in statements)
    assert any("outside_window_witnesses" in sql for sql, _ in statements)
    assert older not in shown and older not in rendered
    record_property("called_statements", len(statements))
    assert len(statements) <= 20, _statement_summary(statements)


def _statement_summary(statements):
    return "\n".join(" ".join(sql.split())[:175] for sql, _ in statements)


async def _measure(conn, sql, args=None):
    rows = await conn.execute(sa.text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql), args or {})
    return _plan_receipt(rows.scalar_one()[0]["Plan"])


def _sql(statement):
    return str(
        statement.compile(
            dialect=postgresql.dialect(paramstyle="named"),
            compile_kwargs={"literal_binds": True},
        )
    )


def _require_bounded_growth(baseline, bigger, index, record_property, *, alternate_index=None):
    page_comparison = _portable_page_comparison(baseline, bigger)
    record_property(index, json.dumps({"1x": baseline, "10x": bigger,
                                      "page_comparison": page_comparison}))
    assert baseline["rows"] > 0 and bigger["rows"] <= baseline["rows"] * 1.25, (baseline, bigger)
    assert baseline["buffers"] > 0, baseline
    _assert_portable_plan(bigger)
    allowed = {index, alternate_index} if alternate_index else {index}
    assert allowed & {name for _, _, name in bigger["executed_access"]}, bigger


_LEXICAL_INDEX = "idx_graph_search_lexical_room_time"
_SEARCH_SCOPE_INDEX = "idx_graph_search_scope"


def _assert_portable_lexical(plan, room_keys):
    # A small exact scope can use either native index to read its key stream.
    assert {_LEXICAL_INDEX, _SEARCH_SCOPE_INDEX} & {
        name for _, _, name in plan["executed_access"]
    }, plan
    assert plan["lexical_keys"] <= LEXICAL_SCOPE_ROWS + 1, plan
    key_visits = plan["lexical_key_visits"]
    assert key_visits <= LEXICAL_SCOPE_ROWS + room_keys + 1, plan
    graph_visits = sum(rows for name, _, rows in plan["relation_scans"] if name == "graph_search")
    assert graph_visits - key_visits <= LEXICAL_SCOPE_ROWS, plan


async def test_due_discovery_work_ignores_future_guesses(scenario, record_property):
    due = due_guesses(UNIT, REVIEW_PROBE_NOW).order_by(CLAIM.c.window_end, CLAIM.c.id).limit(12)
    async with scenario.engine.begin() as conn:
        readings = []
        for first, last in [(1, 300), (301, 3000)]:
            await seed_review_probe(conn, UNIT, first, last)
            assert [row.id for row in await conn.execute(due)] == ["fixture-guess:1"]
            readings.append(await _measure(conn, _sql(due)))
    _require_bounded_growth(*readings, "idx_q_due_guess_window", record_property)


async def test_common_term_search_work_is_bounded(scenario, record_property):
    statement = lexical_candidates(
        UNIT,
        GraphReadTime(REVIEW_PROBE_NOW),
        None,
        COMMON_REVIEW_TERM,
    )
    async with scenario.engine.begin() as conn:
        readings = []
        for first, last in [(1, 300), (301, 3000)]:
            unit = UNIT if first == 1 else "other-lexical-unit"
            await seed_review_probe(conn, unit, first, last)
            assert len((await conn.scalars(statement)).all()) == 300
            readings.append(await _measure(conn, _sql(statement)))
    _require_bounded_growth(*readings, _LEXICAL_INDEX, record_property,
                            alternate_index=_SEARCH_SCOPE_INDEX)
    _assert_portable_lexical(readings[1], room_keys=0)


async def test_audience_common_term_search_work_is_bounded(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = wire.graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )
    budget = GraphReadBudget(12, 12, 4, 12, 12, 12)
    readings = []
    for first, last in ((1, 300), (301, 3000)):
        unit = UNIT if first == 1 else "other-lexical-unit"
        async with scenario.engine.begin() as conn:
            await seed_review_probe(conn, unit, first, last)
        await _analyze_graph_query_tables(scenario.engine, reader_indexes=True)
        async with engine.open_audience(
            READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
        ) as read:
            with _statement_count(scenario.engine) as statements:
                result = await read.lexical(COMMON_REVIEW_TERM)
            assert result.status == "ok" and len(result.values) == 12
            query, params = next(
                entry for entry in statements if "scoped_lexical_candidates" in entry[0]
            )
            readings.append(_plan_receipt(await _executed_plan(read._conn, query, params)))
            room_keys = len(_permitted_room_keys(read._audience.scope))
    _require_bounded_growth(*readings, _LEXICAL_INDEX, record_property,
                            alternate_index=_SEARCH_SCOPE_INDEX)
    _assert_portable_lexical(readings[1], room_keys)


async def test_lexical_scope_seeks_before_unrelated_rooms(scenario, record_property):
    term = "Generated foreground room calibration"
    key = "foreground-lexical"
    await scenario.claim(key, origin_room=None, content={"text": term})
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = wire.graph_query_engine(scenario.engine, access, LineagePolicy.from_policy(
        scenario.policy, access=access,
    ))
    budget = GraphReadBudget(12, 12, 4, 12, 12, 12)
    readings = []
    for first, last in ((1, 300), (301, 3000)):
        async with scenario.engine.begin() as conn:
            await _seed_request_messages(
                conn, {"unit": UNIT, "first": first, "last": last}, room_lineage=True,
            )
        await _analyze_graph_query_tables(scenario.engine, reader_indexes=True)
        async with engine.open_audience(READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW),
                                       budget) as read:
            with _statement_count(scenario.engine) as statements:
                result = await read.lexical(term)
            assert [row.graph_id for row in result.values] == [key], result
            sql, args = next(
                entry for entry in statements if "scoped_lexical_candidates" in entry[0]
            )
            readings.append(_plan_receipt(await _executed_plan(read._conn, sql, args)))
            room_keys = len(_permitted_room_keys(read._audience.scope))
    _require_bounded_growth(*readings, _LEXICAL_INDEX, record_property)
    _assert_portable_lexical(readings[1], room_keys)


async def test_keyed_open_work_ignores_unrelated_history(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = wire.graph_query_engine(scenario.engine, access, lineage)
    budget = GraphReadBudget(12, 12, 4, 12, 12, 10)
    readings = []
    for first, last in ((1, 300), (301, 3000)):
        async with scenario.engine.begin() as conn:
            await seed_review_probe(conn, UNIT, first, last)
        with _statement_count(scenario.engine) as statements:
            async with store.open_audience(
                READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
            ) as read:
                result = await read.open_rows(("fixture-guess:1",), projection="structure")
                assert [row.graph_id for row in result.values] == ["fixture-guess:1"], result
                [(sql, args)] = [
                    (sql, args) for sql, args in statements
                    if "SELECT registry.id" in sql and "registry.table_name" in sql
                    and "nora_graph_revoked(" in sql
                ]
                readings.append(_plan_receipt(await _executed_plan(read._conn, sql, args)))
    _require_bounded_growth(*readings, "uq_registry_id_unit_kind", record_property)


async def test_replay_coverage_cost_ignores_receipted_history(scenario, record_property):
    statement = ready_page_statement(UNIT, REVIEW_PROBE_NOW, None, 12)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_REPLAY_READY_INPUT), [
            {"unit": UNIT, "graph_id": key, "event_time": at, "source": "messages"}
            for key, at in (
                ("ready-one", REVIEW_PROBE_NOW), ("ready-two", REVIEW_PROBE_NOW),
                *((f"future-{i}", REVIEW_PROBE_NOW + timedelta(days=1)) for i in range(1200)),
            )
        ])
        await conn.execute(sa.text("ANALYZE graph_replay_ready_input"))
        readings = []
        for first, last in ((1, 300), (301, 3000)):
            await conn.execute(sa.insert(GRAPH_REPLAY_RECEIPT), [
                {
                    "unit": UNIT, "pass_id": f"historical-pass-{index}",
                    "clock": REVIEW_PROBE_NOW.replace(year=REVIEW_PROBE_NOW.year - 1),
                    "inputs": {f"covered-{index}": "generated-digest"},
                }
                for index in range(first, last + 1)
            ])
            await conn.execute(sa.text("ANALYZE graph_replay_receipt_input"))
            rows = (await conn.execute(statement)).all()
            assert [(row.graph_id, row.covered) for row in rows] == [
                ("ready-one", False), ("ready-two", False),
            ]
            readings.append(await _measure(conn, _sql(statement)))
    _require_bounded_growth(*readings, "idx_graph_replay_ready_input_order", record_property)
    assert all(
        "pk_graph_replay_receipt_input" in {index for _, _, index in reading["executed_access"]}
        for reading in readings
    ), readings


async def test_live_vector_search_uses_ann_index(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    retrieval = SqlRetrieval(scenario.engine, access, lineage, RECALL_MODEL)
    async with scenario.engine.begin() as conn:
        vector, *_ = await seed_distinguishable_recall(conn, UNIT)
        await grow_distinguishable_recall_scope(conn, UNIT, DENSE_FIXTURE_ROWS)
    await asyncio.to_thread(
        prepare_graph_query_schema,
        scenario.engine.url.render_as_string(hide_password=False),
        reader_indexes=True,
    )
    readings = {}
    for occasion in ("called", "wake"):
        bounds = declaration(occasion).bounds(REVIEW_PROBE_NOW)
        readings[occasion] = await measure_retrieval_vector(
            scenario.engine, retrieval, vector, bounds,
        )
    record_property("dense_vector_plans", json.dumps(readings))
    for read in readings.values():
        assert read["ids"] and read["ids"][0] == "fixture-guess:701" and not read["cause"], read
        assert any(scan["index"] == "idx_graph_search_embedding_256"
                   and "subvector(embedding, 1, 256)" in scan["order"]
                   and scan["loops"] > 0
                   for scan in read["plans"]), read
        # The exact branch can have a planned table scan. Its scans never start.
        probes = [scan for scan in read["plans"]
                  if scan["phase"] == "scope_count" and scan["loops"]]
        assert len(probes) == 1, read
        [probe] = probes
        assert probe["index"] == "idx_graph_search_vector_room_time", probe
        assert probe["type"] == "Index Only Scan" and probe["heap_fetches"] == 0, probe
        assert 0 < probe["rows"] <= EXACT_VECTOR_SCOPE_ROWS + 1, probe
        scoring = [scan for scan in read["plans"] if scan["phase"] == "exact_scoring"]
        assert scoring and all(scan["loops"] == scan["rows"] == 0 for scan in scoring), read
        assert all(scan["type"] != "Seq Scan" or not scan["loops"] for scan in read["plans"]), read
        assert read["temp_read"] == read["temp_written"] == 0, read


async def test_small_scoped_vector_seed_ignores_unrelated_rooms(scenario, record_property):
    templates = await request_growth_templates(scenario, "small")
    cases = None
    readings = {}

    async def measure_requests(db, multiplier):
        nonlocal cases
        if templates:
            foreground = templates[multiplier].foreground
            assert foreground is not None
            _, cases = await request_cases_from_template(replace(scenario, engine=db), foreground)
        elif cases is None:
            setup = await called_path.build_called_context(scenario, clock=NOW)
            cases = await request_cases(scenario, setup, vector_seeded=True)
            await _analyze_graph_query_tables(db, reader_indexes=True)
        readings[multiplier] = await _request_work(db, cases)

    await vector_growth(
        scenario, "small", builds=1, record_property=record_property,
        measure_requests=measure_requests, templates=templates,
    )
    growth = _request_growth_receipt(readings[1], readings[10])
    record_property("small_request_work", json.dumps(readings))
    for name, comparison in growth.items():
        first, grown = (readings[scale][name]["plans"] for scale in (1, 10))
        accesses = (
            {"executed_access": [scan for plan in plans for scan in plan["executed_access"]]}
            for plans in (first, grown)
        )
        comparison["page_comparison"] = _portable_page_comparison(*accesses)
    record_property("small_request_growth", json.dumps(growth, sort_keys=True))
    for name, comparison in growth.items():
        assert comparison["rows_margin"] >= 0, (name, "rows", comparison)
        for plan in readings[10][name]["plans"]:
            _assert_portable_plan(plan)
            if "lexical_streams" in plan:
                _assert_portable_lexical(plan, plan["lexical_streams"])


@pytest.mark.parametrize(("rows", "buffers", "level", "descents", "passes"), (
    (1, 4, 2, 1, True),
    (1, 5, 2, 1, False),
    (1, 4, 1, 1, False),
    (1, 5, 2, 2, False),
    (2, 4, 2, 1, False),
))
def test_depth_allowance_counts_only_added_pages_in_existing_descents(
    rows, buffers, level, descents, passes,
):
    def read(rows, buffers, level, descents):
        return {"point": {"rows": rows, "buffers": buffers,
                          "btree": {"index": {"level": level, "descents": descents}}}}

    growth = _request_growth_receipt(read(1, 3, 1, 1), read(rows, buffers, level, descents))
    if passes:
        _assert_request_work_growth(growth)
    else:
        with pytest.raises(AssertionError):
            _assert_request_work_growth(growth)


def test_row_work_counts_native_scans_and_scalar_subplans_once():
    claim = {"Node Type": "Index Scan", "Relation Name": "claim", "Actual Rows": 1,
             "Actual Loops": 12, "Parent Relationship": "SubPlan"}
    direct = {"Node Type": "Index Scan", "Relation Name": "registry", "Actual Rows": 12,
              "Actual Loops": 1, "Plans": [claim]}
    candidates = {"Node Type": "Bitmap Index Scan", "Index Name": "pk_registry",
                  "Actual Rows": 12, "Actual Loops": 1, "Parent Relationship": "Outer"}
    bitmap = {**direct, "Node Type": "Bitmap Heap Scan", "Plans": [candidates, claim]}
    assert _plan_work(direct)[0] == _plan_work(bitmap)[0] == 24
    assert _plan_work({**bitmap, "Plans": [candidates]})[0] == 12
    init = {**claim, "Actual Rows": 5, "Actual Loops": 1, "Parent Relationship": "InitPlan"}
    bitmap_with_init = {**bitmap, "Plans": [{**candidates, "Plans": [init]}, claim]}
    assert _plan_work(bitmap_with_init)[0] == 29


def test_portable_growth_reports_pages_and_enforces_executed_work():
    index = "idx_graph_search_scope"
    seek = {"Node Type": "Index Scan", "Index Name": index, "Relation Name": "graph_search",
            "Actual Rows": 10, "Actual Loops": 1, "Shared Hit Blocks": 10}
    scan = {"Node Type": "Seq Scan", "Relation Name": "graph_search",
            "Actual Rows": 10, "Actual Loops": 1, "Shared Hit Blocks": 2}
    grown = {**seek, "Shared Hit Blocks": 20}

    def check(first, second):
        receipts = {}
        _require_bounded_growth(_plan_receipt(first), _plan_receipt(second), index,
                                receipts.__setitem__)
        return json.loads(receipts[index])

    assert check(scan, grown)["page_comparison"] == "1x table scan"
    receipt = check(seek, grown)
    assert receipt["page_comparison"] == "same family"
    assert receipt["10x"]["buffers"] / receipt["1x"]["buffers"] == 2
    with pytest.raises(AssertionError):
        check(scan, {**grown, "Actual Rows": 20})
    with pytest.raises(AssertionError):
        check(seek, {**grown, "Index Name": "unrelated_index"})
    with pytest.raises(AssertionError):
        check(seek, {**seek, "Plans": [{**scan, "Actual Rows": 0}]})
    check(seek, {**seek, "Plans": [{**scan, "Actual Rows": 0, "Actual Loops": 0}]})
    for temp_io in ("Temp Read Blocks", "Temp Written Blocks"):
        with pytest.raises(AssertionError):
            check(seek, {**grown, temp_io: 1})


@pytest.mark.fresh_database
async def test_missing_vector_index_refuses_approximate_work_with_a_typed_cause(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = wire.graph_query_engine(scenario.engine, access, lineage)
    async with scenario.engine.begin() as conn:
        await conn.exec_driver_sql("DROP INDEX idx_graph_search_embedding_256")
        vector, *_ = await seed_distinguishable_recall(conn, UNIT)
        await grow_distinguishable_recall_scope(conn, UNIT, DENSE_FIXTURE_ROWS)
    budget = GraphReadBudget(20, 128, 4, 20, 1, 10)
    time = GraphReadTime(REVIEW_PROBE_NOW)
    async with engine.open_audience(READ, frozenset(), time, budget) as read:
        result = await read.vector(vector, RECALL_MODEL)
        assert (result.status, result.cause, result.values) == (
            "unavailable", "vector_index_unavailable", (),
        )
        keyed = await read.open_rows(("fixture-guess:701",))
        assert (keyed.status, [row.graph_id for row in keyed.values]) == (
            "ok", ["fixture-guess:701"],
        )


async def test_vector_seed_returns_exact_visible_neighbour(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = wire.graph_query_engine(scenario.engine, access, lineage)
    async with scenario.engine.begin() as conn:
        await seed_ann_probe(conn, UNIT, PERSON)
        eligible = (await conn.execute(sa.text("""
            SELECT graph_id, distance FROM (
                SELECT graph_id, embedding <=> (ARRAY[1::real] ||
                    array_fill(0::real, ARRAY[2047]))::halfvec(2048) AS distance
                FROM graph_search
                WHERE unit = :unit AND exposure != 'operator'
                  AND NOT excluded_identities && ARRAY[CAST(:person AS text)]
            ) AS eligible ORDER BY distance + 0 LIMIT 1
        """), {"unit": UNIT, "person": PERSON})).first()
        assert eligible is not None and eligible.graph_id == "fixture-guess:1", eligible
    budget = GraphReadBudget(20, 12, 4, 20, 1, 10)
    async with store.open_audience(
        READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
    ) as read:
        nearest = await read.vector([1.0, *([0.0] * 2047)], "fixture-model")
    assert [row.graph_id for row in nearest.values] == ["fixture-guess:1"], nearest


async def test_vector_model_transition_counts_only_the_query_model(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    db = scenario.engine
    store = wire.graph_query_engine(db, access, lineage)
    current_model = "fixture-model"
    old_model = "fixture-previous-model"
    vector = [1.0, *([0.0] * 2047)]
    nearest = "fixture-guess:1"
    old_limit = 2 * EXACT_VECTOR_SCOPE_ROWS + 1
    term = "Generated dictionary calibration moonstone"
    earlier_term = "Generated marmot cartography dulcimer"
    await scenario.claim(
        "old-model-text", exposure="external", content={"text": term},
        occurred_at=REVIEW_PROBE_NOW - timedelta(hours=1),
    )
    await scenario.claim("older-model-text", exposure="external", content={"text": earlier_term})
    search = GRAPH_SEARCH.c
    async with db.begin() as conn:
        await seed_ann_probe(conn, UNIT, PERSON, nearer=0, total=1)
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            search.unit == UNIT, search.graph_id.in_(("old-model-text", "older-model-text")),
        ).values(embedding=vector, embedding_model=old_model))
    await _seed_model_transition_cohort(db, 2, old_limit, old_model, angle=0.001, spread=0.008)
    await _analyze_graph_query_tables(db, reader_indexes=True)
    small = await measure_vector(db, store, model=current_model, compare=False)
    assert (small["status"], small["ids"]) == ("ok", [nearest]), small
    assert "idx_graph_search_vector_room_time" in small["indexes"], small
    assert "idx_graph_search_embedding_256" not in small["indexes"], small

    await _seed_model_transition_cohort(
        db, old_limit + 1, old_limit + EXACT_VECTOR_SCOPE_ROWS, current_model,
        angle=0.250, spread=0.400,
    )
    await _analyze_graph_query_tables(db, reader_indexes=True)
    # A request with more slots than its candidate budget must disclose the stop.
    grown = await measure_vector(db, store, model=current_model, candidates=128, slots=129,
                                 compare=False, compare_confirmation=True)
    record_property("vector_model_transition", json.dumps({"exact": small, "approximate": grown}))
    scan, = [plan for plan in grown["plans"] if plan["index"] == "idx_graph_search_embedding_256"]
    assert "embedding_model" in scan["filter"] and current_model in scan["filter"], grown
    assert all(key == nearest or (key.startswith("fixture-guess:")
               and int(key.rsplit(":", 1)[1]) > old_limit) for key in grown["ids"]), grown
    assert grown["status"] == "partial", grown
    assert grown["stop"] == {"operation": "vector", "bound": "candidates"}, grown

    service = wire.retrieval(db, access, lineage, FakeQueryEmbedder({term: vector}), current_model)
    result = await service.retrieve(
        READ, RetrievalAnchors(query=term), BOUNDS, now=REVIEW_PROBE_NOW,
    )
    assert result.status == "partial", result
    assert "old-model-text" in {row.graph_id for row in result.rows}, result
    async with store.open_audience(
        READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), GraphReadBudget(20, 128, 4, 20, 1, 12),
    ) as read:
        earlier = await read.lexical(earlier_term)
    assert earlier.status == "partial" and earlier.stop is not None, earlier
    assert (earlier.stop.operation, earlier.stop.bound) == ("lexical", "breadth"), earlier
    assert all(row.graph_id != "older-model-text" for row in earlier.values), earlier
    record_property("model_transition_retrieval", json.dumps({
        "status": result.status, "cause": result.cause,
        "ids": [row.graph_id for row in result.rows],
    }))


async def test_vector_scope_budget_counts_keys_before_admission(scenario, record_property):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    db = scenario.engine
    store = wire.graph_query_engine(db, access, lineage)
    model = "fixture-model"
    async with db.begin() as conn:
        await seed_ann_probe(conn, UNIT, PERSON, nearer=0, total=1)
    await _seed_model_transition_cohort(db, 2, EXACT_VECTOR_SCOPE_ROWS, model,
                                        angle=0.250, spread=0.400)
    async with db.begin() as conn:
        await conn.execute(sa.text("""
            UPDATE claim SET excluded_identities = ARRAY[CAST(:person AS text)]
            WHERE unit=:unit AND id IN (
                SELECT 'fixture-guess:' || n FROM generate_series(2, 20) n
            )
        """), {"person": PERSON, "unit": UNIT})
    await _analyze_graph_query_tables(db, reader_indexes=True)
    exact = await measure_vector(db, store, model=model, candidates=128, compare=False)
    overflow = EXACT_VECTOR_SCOPE_ROWS + 1
    await _seed_model_transition_cohort(db, overflow, overflow, model, angle=0.8, spread=0.1)
    await _analyze_graph_query_tables(db, reader_indexes=True)
    approximate = await measure_vector(db, store, model=model, candidates=128, compare=False)
    record_property("vector_key_scope_boundary", json.dumps({
        "exact": exact, "approximate": approximate,
    }))
    for result in (exact, approximate):
        assert (result["status"], result["ids"]) == ("ok", ["fixture-guess:1"]), result
    vector_index = "idx_graph_search_embedding_256"
    assert vector_index not in exact["indexes"], exact
    assert vector_index in approximate["indexes"], approximate
    count = [plan for plan in exact["plans"] if plan["phase"] == "scope_count"]
    scoring = [plan for plan in exact["plans"] if plan["phase"] == "exact_scoring"]
    assert sum(plan["rows"] for plan in count) <= EXACT_VECTOR_SCOPE_ROWS + 1, count
    # Each model key is fetched once for prefix scoring. Only the shortlist
    # may be visited a second time, to score its full vectors.
    assert sum(plan["rows"] for plan in scoring) <= EXACT_VECTOR_SCOPE_ROWS + 128, scoring
    assert sum(plan["rows_after_filter"] for plan in scoring) >= EXACT_VECTOR_SCOPE_ROWS, scoring


async def _seed_model_transition_cohort(db, first, last, model, *, angle, spread):
    for low in range(first, last + 1, 4000):
        high = min(last, low + 3999)
        async with db.begin() as conn:
            await seed_review_probe(conn, UNIT, low, high)
            await conn.execute(sa.text("""
                WITH scope AS (
                    SELECT n, CAST(:angle AS double precision)
                        + CAST(:spread AS double precision) * (n % 1000) / 1000.0 AS radius
                      FROM generate_series(CAST(:low AS integer), CAST(:high AS integer)) n
                )
                UPDATE graph_search AS search
                   SET embedding = (ARRAY[cos(radius)::real,
                       (sin(radius) * cos(n * 0.618))::real,
                       (sin(radius) * sin(n * 0.618))::real]
                       || array_fill(0::real, ARRAY[2045]))::halfvec(2048),
                       embedding_model = :model
                  FROM scope WHERE search.unit = :unit AND search.graph_id = 'fixture-guess:' || n
            """), {"unit": UNIT, "low": low, "high": high, "model": model,
                     "angle": angle, "spread": spread})


async def test_small_vector_scope_returns_exact_neighbour_with_bounded_work(
    scenario, record_property,
):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = wire.graph_query_engine(scenario.engine, access, lineage)
    budget = GraphReadBudget(20, 12, 4, 20, 1, 10)
    vector = [1.0, *([0.0] * 2047)]
    work = []
    for after, total in ((0, 300), (300, 3000)):
        async with scenario.engine.begin() as conn:
            if not after:
                await seed_ann_probe(conn, UNIT, PERSON, total=20)
            await seed_ann_probe(conn, "outside-unit", PERSON, total=total, after=after)
        await asyncio.to_thread(
            prepare_graph_query_schema, scenario.engine.url.render_as_string(hide_password=False),
            reader_indexes=True,
        )
        async with store.open_audience(
            READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
        ) as read:
            with _statement_count(scenario.engine) as statements:
                nearest = await read.vector(vector, "fixture-model")
            assert nearest.status == "ok"
            assert [row.graph_id for row in nearest.values] == ["fixture-guess:1"], nearest
            queries = [(sql, args) for sql, args in statements if "FROM graph_search" in sql]
            assert len(queries) == 1, _statement_summary(queries)
            (sql, args), = queries
            plan = await _executed_plan(read._conn, sql, args)
            work.append(_plan_receipt(plan))
    # With only twenty matching unit rows, either index can serve a bounded exact read.
    _require_bounded_growth(*work, "idx_graph_search_vector_room_time", record_property,
                            alternate_index="idx_graph_search_scope")


async def test_vector_search_excludes_more_neighbours_than_initial_breadth(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = wire.graph_query_engine(scenario.engine, access, lineage)
    scope_denials = tuple(f"fixture-guess:{index}" for index in range(2, 202))
    room_denials = tuple(f"fixture-guess:{index}" for index in range(202, 207))
    hides = tuple(f"fixture-guess:{index}" for index in range(207, 227))
    async with scenario.engine.begin() as conn:
        await seed_ann_probe(conn, UNIT, PERSON, nearer=225)
        await conn.execute(sa.update(CLAIM).where(
            CLAIM.c.unit == UNIT, CLAIM.c.id.in_(room_denials),
        ).values(
            excluded_identities=[], origin_room=f"signal:{OTHER_ROOM}",
            lineage=Lineage.of({ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json(),
        ))
        await conn.execute(sa.update(CLAIM).where(
            CLAIM.c.unit == UNIT, CLAIM.c.id.in_(hides),
        ).values(state="hidden"))
        await conn.execute(sa.text("ANALYZE graph_search"))
    budget = GraphReadBudget(20, 12, 4, 20, 1, 10)
    async with store.open_audience(
        READ, frozenset(), GraphReadTime(REVIEW_PROBE_NOW), budget,
    ) as read:
        nearest = await read.vector([1.0, *([0.0] * 2047)], "fixture-model")
    returned = {row.graph_id for row in nearest.values}
    assert returned and returned.isdisjoint((*scope_denials, *room_denials, *hides)), nearest
    assert "fixture-guess:1" in returned or nearest.status == "partial", nearest
