"""Exercise event windows and outside-window witnesses through audience retrieval."""

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_EXCHANGE, GRAPH_SEARCH, REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.memory import wire
from nora.memory.adapters.query_engine_evidence import later_evidence
from nora.memory.adapters.query_engine_matches import exact_matches
from nora.memory.domain.query_engine import (
    REVISIONS_UNREAD,
    GraphReadBudget,
    GraphReadTime,
    SeedWindow,
)
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalBounds
from tests.fixtures.graph_query_measurements import _statement_count
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_retrieval_scope import (
    AT,
    PERSON,
    READ,
    ROOM,
    UNIT,
    claim_values,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario

QUERY = "zebra quartz harmonica needle"
MODEL = "fixture-model"
OLDER = AT - timedelta(days=20)
RECENT = AT - timedelta(days=1)
LATER = AT + timedelta(days=1)
AFTER_CEILING = AT + timedelta(days=3)
BOUNDS = RetrievalBounds(0, 4, 1, AT - timedelta(days=7), AT, AT + timedelta(days=2))
NEAR = [1.0, *([0.0] * 2047)]
FAR = [0.0, 1.0, *([0.0] * 2046)]
TIME = GraphReadTime(AT, BOUNDS.ceiling, seed_window=SeedWindow(BOUNDS.since, BOUNDS.until))
BUDGET = GraphReadBudget(20, 128, 20, 1, 12)


async def _read(scenario, operation):
    reader = scenario.service(model=MODEL)._reader
    async with reader.open_retrieval(READ, frozenset(), None, BOUNDS, AT) as read:
        if operation == "vector":
            return await read.vector(NEAR)
        return await read.lexical(QUERY)


def _engine(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return wire.graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )


async def _items(scenario, keys, at, *, body=QUERY, embedding=None, model=MODEL):
    """Seed indexed exchanges, each carrying one transcript message."""
    base = int(at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": f"{key}-message", "unit": UNIT, "kind": "item", "table_name": "messages"}
            for key in keys
        ])
        await conn.execute(sa.insert(REGISTRY), [
            {"id": key, "unit": UNIT, "kind": "aggregate", "table_name": "graph_exchange"}
            for key in keys
        ])
        inserted = await conn.execute(sa.insert(MESSAGES).returning(MESSAGES.c.id), [
            {"graph_id": f"{key}-message", "unit": UNIT, "platform": "signal",
             "conversation_id": ROOM, "origin_room": ROOM, "conversation_type": "group",
             "sender_id": PERSON, "ts": base + index, "occurred_at": at, "asserted_at": at,
             "person_id": PERSON, "identities": [PERSON], "body": body}
            for index, key in enumerate(keys)
        ])
        native_ids = [row[0] for row in inserted.all()]
        await conn.execute(sa.insert(GRAPH_EXCHANGE), [
            {"graph_id": key, "unit": UNIT, "platform": "signal", "conversation_id": ROOM,
             "origin_room": ROOM, "first_ts": base + index, "first_id": native_ids[index],
             "last_ts": base + index, "last_id": native_ids[index], "text": f"Unknown: {body}",
             "members": [f"{key}-message"], "kind": "aggregate", "basis": "computed",
             "writer": "fixture", "occurred_at": at, "asserted_at": at, "valid_from": at,
             "identities": [PERSON],
             "lineage": Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json()}
            for index, key in enumerate(keys)
        ])
        if embedding is not None:
            await conn.execute(sa.update(GRAPH_SEARCH).where(
                GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id.in_(keys),
            ).values(embedding=embedding, embedding_model=model))


# The index finds the nearest before anybody is asked who may be shown them, and looks at so many.
@pytest.mark.parametrize("approximate", [
    pytest.param(False, id="exact", marks=pytest.mark.beside_closed_rows(
        "query_engine_session._current")),
    pytest.param(True, id="approximate"),
])
async def test_vector_window_precedes_count_and_global_shortlist(
    scenario, monkeypatch, approximate,
):
    # In the approximate case the bounded in-window stream still crosses the branch threshold.
    if approximate:
        monkeypatch.setattr("nora.memory.adapters.query_engine_search.EXACT_VECTOR_SCOPE_ROWS", 3)
    await _items(scenario, tuple(f"old-{i:03}" for i in range(130)), OLDER, embedding=NEAR)
    await _items(scenario, ("inside",), RECENT, embedding=FAR)
    if approximate:
        await _items(scenario, ("inside-b", "inside-c", "inside-d"), RECENT,
                     embedding=[0.0, -1.0, *([0.0] * 2046)])
    await _items(scenario, ("later",), LATER, embedding=NEAR)
    with _statement_count(scenario.engine) as statements:
        result = await _read(scenario, "vector")
    assert result.ids[0:1] == ("inside",), result
    assert set(result.ids) <= {"inside", "inside-b", "inside-c", "inside-d"}
    assert "time_window" in result.reasons
    assert any("ann_vector_candidates" in sql for sql, _ in statements) == approximate


async def test_a_plan_is_found_from_when_it_was_told_and_not_only_once_its_day_has_come(scenario):
    for key, told in (("dinner", RECENT), ("long-told", OLDER)):
        await scenario.claim(key, part="situation", sort="plan", identities=[PERSON],
                             asserted_at=told, valid_from=LATER, valid_to=LATER)
    window = GraphReadTime(AT, seed_window=SeedWindow(RECENT, AT))
    async with _engine(scenario).open_audience(READ, frozenset(), window, BUDGET) as read:
        rows = (await exact_matches(read, RetrievalAnchors(person_ids=(PERSON,)))).values
    assert {row.graph_id for row in rows} == {"dinner", "long-told"}


@pytest.mark.parametrize("unscoped", (False, True), ids=("audience", "unscoped"))
async def test_vector_ceiling_without_window_excludes_future_keys_before_count(
    scenario, monkeypatch, unscoped,
):
    monkeypatch.setattr("nora.memory.adapters.query_engine_search.EXACT_VECTOR_SCOPE_ROWS", 1)
    await _items(scenario, ("at-ceiling",), AT, embedding=FAR)
    await _items(scenario, ("after-ceiling",), LATER, embedding=NEAR)
    engine = _engine(scenario)
    time = GraphReadTime(LATER, event_ceiling=AT)
    reader = (engine.open_mechanical(UNIT, time, BUDGET) if unscoped
              else engine.open_audience(READ, frozenset(), time, BUDGET))
    with _statement_count(scenario.engine) as statements:
        async with reader as read:
            result = await read.vector(NEAR, MODEL)
    assert result.status == "ok", result
    assert tuple(row.graph_id for row in result.values) == ("at-ceiling",), result
    assert any("exact_vector_shortlist" in sql for sql, _ in statements)
    assert not any("ann_vector_candidates" in sql for sql, _ in statements), result


async def test_lexical_explicit_end_is_applied_before_the_newest_sample(scenario, monkeypatch):
    monkeypatch.setattr("nora.memory.adapters.query_engine_search.LEXICAL_SCOPE_ROWS", 3)
    await _items(scenario, ("inside",), RECENT, body=QUERY + " note")
    await _items(scenario, ("later-a", "later-b", "later-c", "later-d"), LATER)
    result = await _read(scenario, "lexical")
    assert result.ids == ("inside",), result
    assert result.reasons == ("time_window",)


@pytest.mark.parametrize(("operation", "qualifies"), [
    ("lexical", True), ("lexical", False), ("vector", True), ("vector", False),
])
async def test_seed_witness_matches_term_or_embedding_model(scenario, operation, qualifies):
    await _items(scenario, ("inside",), RECENT, embedding=FAR)
    await _items(scenario, ("older",), OLDER,
                 body=QUERY if operation == "vector" or qualifies else "Synthetic filler",
                 embedding=FAR, model=MODEL if qualifies else "other-model")
    await _items(scenario, ("after-ceiling",), AFTER_CEILING, embedding=NEAR)
    result = await _read(scenario, operation)
    assert result.ids == ("inside",)
    assert ("time_window" in result.reasons) is qualifies
    async with _engine(scenario).open_audience(READ, frozenset(), TIME, BUDGET) as read:
        if operation == "lexical":
            seed = await read.lexical(QUERY)
        else:
            seed = await read.vector(NEAR, MODEL)
    assert seed.outside_seed_window == ("witness" if qualifies else "none"), seed


async def test_overflow_without_a_lexical_witness_sets_the_window_limit(scenario):
    await _items(scenario, ("inside",), RECENT)
    await _items(scenario, tuple(f"older-{i:02}" for i in range(33)), OLDER,
                 body="Synthetic filler")
    result = await scenario.service().retrieve(
        READ, RetrievalAnchors(query=QUERY), BOUNDS, now=AT,
    )
    assert [row.graph_id for row in result.rows] == ["inside"]
    assert result.status == "ok" and "time_window" in result.limits, result
    async with _engine(scenario).open_audience(READ, frozenset(), TIME, BUDGET) as read:
        seed = await read.lexical(QUERY)
    assert seed.outside_seed_window == "unproved", seed


async def test_forgotten_denied_and_inactive_rows_do_not_witness_older_lexical_matches(scenario):
    await _items(scenario, ("inside",), RECENT)
    await _items(scenario, ("forgotten",), OLDER)
    intake = wire.memory_intake(scenario.engine, _registration())
    await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten",), at=AT)
    denied_lineage = Lineage.of({ROW: (message("signal:denied-room"),)}).to_json()
    await scenario.exchange("denied", QUERY, at=OLDER, dm=True, room="denied-room",
                            lineage=denied_lineage)
    await scenario.claim("inactive", asserted_at=OLDER, state="retired",
                         content={"text": QUERY})
    result = await _read(scenario, "lexical")
    exchange = GRAPH_EXCHANGE.c
    async with scenario.engine.connect() as conn:
        members = await conn.scalar(sa.select(exchange.members).where(
            exchange.unit == UNIT, exchange.graph_id == "inside", exchange.state == "live",
        ))
    assert members == ["inside-message"]
    assert result.ids == ("inside",) and "time_window" not in result.reasons, result


async def test_seed_does_not_inherit_score_from_out_of_window_predecessor(scenario):
    await scenario.claim("older-root", asserted_at=OLDER, content={"text": QUERY})
    await scenario.graph.revise(CLAIM, claim_values(
        "recent-head", replaces="older-root", asserted_at=RECENT,
        content={"text": "Synthetic filler"},
    ))
    result = await _read(scenario, "lexical")
    assert result.ids == (), result


@pytest.mark.parametrize("operation", ("lexical", "vector"))
async def test_unscoped_seed_requires_raw_stream_to_fit_window_budget(
    scenario, operation, monkeypatch,
):
    name = "LEXICAL_SCOPE_ROWS" if operation == "lexical" else "EXACT_VECTOR_SCOPE_ROWS"
    monkeypatch.setattr(f"nora.memory.adapters.query_engine_search.{name}", 2)
    await _items(scenario, ("inside",), RECENT, embedding=FAR)
    await _items(scenario, ("older-one",), OLDER, embedding=NEAR)
    engine = _engine(scenario)

    async def search():
        async with engine.open_mechanical(UNIT, TIME, BUDGET) as read:
            return await read.lexical(QUERY) if operation == "lexical" else (
                await read.vector(NEAR, MODEL)
            )

    result = await search()
    assert result.status == "ok"
    assert [row.graph_id for row in result.values] == ["inside"]
    assert result.outside_seed_window == "witness"
    await _items(scenario, ("older-two",), OLDER, embedding=NEAR)
    result = await search()
    assert result.status == "unavailable" and not result.values
    assert "all_rooms" in result.cause


async def test_a_search_of_the_newest_alone_still_tells_of_the_row_it_could_not_follow(
    scenario, monkeypatch,
):
    monkeypatch.setattr("nora.memory.adapters.query_engine_search.LEXICAL_SCOPE_ROWS", 3)
    follow_at_most(monkeypatch, 1)
    await _items(scenario, ("inside", "beside"), RECENT)
    await scenario.claim("first", asserted_at=RECENT, content={"text": QUERY})
    for before, after in (("first", "second"), ("second", "third")):
        await scenario.graph.revise(CLAIM, claim_values(
            after, replaces=before, asserted_at=RECENT, content={"text": QUERY}))
    budget = GraphReadBudget(20, 128, 20, 20, 12)
    async with _engine(scenario).open_audience(READ, frozenset(), TIME, budget) as read:
        found = await read.lexical(QUERY)
    assert found.reasons == ("lexical_breadth", REVISIONS_UNREAD), found
    assert found.status == "partial"


@pytest.mark.parametrize(("noted", "said", "looks_at", "outside"), [
    (10, (1, 2), 20, "none"),
    (10, (1, 8), 20, "witness"),
    # Only the newest are looked at: what came between the note and the window is not.
    (10, (1, 2, 3, 4, 8), 3, "unproved"),
    (6, (1, 2, 3, 4, 5), 3, "none"),
])
@pytest.mark.beside_closed_rows("query_engine_evidence.later_evidence")
async def test_what_came_after_a_note_says_where_it_lies_outside_the_time_asked_for(
    scenario, noted, said, looks_at, outside,
):
    await pointers(scenario)
    await scenario.claim("note", asserted_at=AT - timedelta(days=noted), identities=[PERSON])
    await write_edge(scenario, "note", "person-here", "about")
    for days in said:
        await scenario.item(f"said-{days}", at=AT - timedelta(days=days))
    async with _engine(scenario).open_audience(
        READ, frozenset(), TIME, GraphReadBudget(20, looks_at, 64, 20, 12),
    ) as read:
        later = await later_evidence(read, ("note",), AT)
    assert later.outside_seed_window == outside, later
    assert [row.graph_id for _, row in later.values] == [f"said-{n}" for n in said[:looks_at]]
    assert (later.stop is not None) is (len(said) > looks_at)


async def test_notes_about_the_same_person_take_no_place_of_what_came_after_them(scenario):
    await pointers(scenario)
    notes = tuple(f"note-{n}" for n in range(3))
    for n, note in enumerate(notes):
        await scenario.claim(note, asserted_at=AT - timedelta(days=5, hours=n), identities=[PERSON])
        await write_edge(scenario, note, "person-here", "about")
    for days in (1, 2, 3, 4):
        await scenario.item(f"said-{days}", at=AT - timedelta(days=days))
    async with _engine(scenario).open_audience(
        READ, frozenset(), TIME, GraphReadBudget(20, 20, 64, 3, 12),
    ) as read:
        later = await later_evidence(read, notes, AT)
    assert [row.graph_id for _, row in later.values] == [
        f"said-{days}" for days in (1, 2, 3) for _ in notes]
    assert later.stop is not None and later.stop.bound == "rows"
