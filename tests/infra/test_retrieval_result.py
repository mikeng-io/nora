"""Read current and historical graph facts with their evidence and outcome."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_SEARCH, INTENTION
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import MESSAGES
from nora.memory.domain.retrieval import (
    EvidenceHandle,
    RetrievalAnchors,
    RetrievedEdge,
    RetrievedIdentity,
    RetrievedReference,
)
from nora.persons import Life360Membership
from nora.policy import Policy
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    PERSON,
    READ,
    ROOM,
    UNIT,
    claim_values,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_gatherings import _taken_back_stay

scenario = scope_scenario


@pytest.mark.parametrize("dense", ["fact", "evidence"])
async def test_profile_reports_edge_stops_on_claims_and_their_evidence(scenario, dense):
    await scenario.entity("subject", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.claim("fact", reasoning="told", identities=[PERSON])
    await scenario.item("evidence")
    await write_edge(scenario, "fact", "subject", "about")
    await write_edge(scenario, "fact", "evidence", "cites")
    for index in range(33):
        key = f"topic-{index}"
        await scenario.entity(key)
        await write_edge(scenario, dense, key, "about")
    service = scenario.service()
    for limit, stop in ((30, None), (16, "edges_limit")):
        result = await service.read_claims(
            READ, ("subject",), replace(BOUNDS, rows=limit), concerns=frozenset(),
            as_of=None, now=AT,
        )
        assert (result.status, result.cause) == ("ok", None)
        assert result.limits == ((stop,) if stop else ())
        loaded = {row.graph_id: row for row in result.rows}
        assert loaded[dense].edge_cause == stop
        if stop is None:
            assert set(loaded) == {"fact", "evidence"}


async def test_superseded_seed_loads_its_successor(scenario) -> None:
    await scenario.claim("initial-claim")
    await scenario.graph.revise(CLAIM, claim_values(
        "current-claim", replaces="initial-claim", content={"text": "Current content"},
    ))
    result = await scenario.service().retrieve(READ, references("initial-claim"), BOUNDS)
    assert result.status == "ok"
    (current,) = result.rows
    assert (current.graph_id, current.content, current.distance) == (
        "current-claim", {"text": "Current content"}, 0,
    )


async def test_exact_edge_seed_carries_its_type_and_endpoints(scenario) -> None:
    await scenario.claim("claim")
    await scenario.item("evidence")
    edge_id = f"edge:{uuid4().hex}"
    await scenario.graph.create(EDGE, {
        "id": edge_id, "unit": UNIT, "kind": "edge", "type": "cites",
        "src_id": "claim", "dst_id": "evidence", "basis": "computed",
        "state": "live", "exposure": "internal", "writer": "fixture", "asserted_at": AT,
    })
    result = await scenario.service().retrieve(READ, references(edge_id), BOUNDS)
    assert result.status == "ok"
    (edge,) = result.rows
    assert (edge.graph_id, edge.kind, edge.content) == (
        edge_id, "edge", {"type": "cites", "src_id": "claim", "dst_id": "evidence"},
    )


async def test_stale_index_text_never_revives_a_retired_claim(scenario) -> None:
    await scenario.claim("retired-claim", content={"text": "Archive evidence"}, state="retired")
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(GRAPH_SEARCH.c.text).where(
            GRAPH_SEARCH.c.graph_id == "retired-claim",
        )) == "Archive evidence"
    service = scenario.service()
    search = await service.retrieve(READ, RetrievalAnchors(query="Archive evidence"), BOUNDS)
    assert search.status == "nothing_found"
    exact = await service.retrieve(READ, references("retired-claim"), BOUNDS)
    assert exact.status == "ok"
    assert [row.state for row in exact.rows] == ["retired"]


async def test_rows_explain_their_identity_scope_time_people_evidence_and_endings(scenario) -> None:
    later = AT + timedelta(hours=1)
    await scenario.item("cited-item")
    await scenario.item("deleted-item", at=AT - timedelta(hours=1))
    await scenario.claim("recorded-claim", identities=[PERSON], valid_from=AT)
    await scenario.graph.create(INTENTION, {
        "id": "held-intention", "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal", "origin_room": ROOM,
        "asserted_at": AT, "owner": "nora", "owed_to": PERSON, "identities": [PERSON],
        "form": "achieve", "done_when_form": "act_event", "done_when": {"act": "fixture"},
        "drop_when_form": "deadline", "drop_when": {"at": later.isoformat()},
        "deadline": later, "review_time": later, "delivery_mode": "when_it_comes_up",
    })
    await write_edge(scenario, "recorded-claim", "cited-item", "cites")
    await write_edge(scenario, "recorded-claim", "deleted-item", "cites")
    await write_edge(scenario, "held-intention", "cited-item", "cites")
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
        await tombstone_items(conn, MESSAGES, MESSAGES.c.graph_id == "deleted-item")
    result = await scenario.service().retrieve(
        READ, references("recorded-claim", "held-intention"), BOUNDS,
    )
    assert result.status == "ok"
    by_id = {row.graph_id: row for row in result.rows}
    claim = by_id["recorded-claim"]
    intention = by_id["held-intention"]
    item = by_id["cited-item"]
    (exchange,) = [row for row in result.rows if row.source == "graph_exchange"]
    assert exchange.evidence == (EvidenceHandle("cited-item"),)
    assert (item.graph_id, item.kind, item.source, item.state, item.basis) == (
        "cited-item", "item", "messages", "live", "observed",
    )
    assert (item.occurred_at, item.asserted_at, item.valid_from, item.valid_to) == (
        AT, AT, AT, None,
    )
    assert (item.origin_room, item.exposure, item.distance, item.already_shown) == (
        ROOM, "external", 1, False,
    )
    assert item.identities == (RetrievedIdentity(PERSON, "author"),)
    assert item.content == {
        "body": "Generated observation", "is_nora": False, "sender_name": None,
    }
    assert (claim.kind, claim.basis, claim.reasoning, claim.confidence) == (
        "claim", "inferred", "deduced", "high",
    )
    assert claim.identities == (RetrievedIdentity(PERSON, "subject"),)
    assert claim.close_when == {"valid_to": None, "window_end": None}
    assert claim.edges == (RetrievedEdge("cites", "recorded-claim", "cited-item"),)
    assert claim.evidence == (EvidenceHandle("cited-item"), EvidenceHandle("deleted-item", True))
    assert (intention.kind, intention.basis, intention.state) == ("intention", "committed", "open")
    assert intention.identities == (
        RetrievedIdentity("nora", "owner"), RetrievedIdentity(PERSON, "owed_to"),
    )
    assert intention.close_when == {
        "done_when": {"act": "fixture"}, "holds_while": None,
        "drop_when": {"at": later.isoformat()},
        "deadline": later.isoformat(), "review_time": later.isoformat(),
        "trigger": None, "ending": None, "ended_at": None,
    }
    assert intention.evidence == (EvidenceHandle("cited-item"),)


async def test_repeat_flag_does_not_change_status_and_new_count_excludes_it(scenario) -> None:
    await scenario.item("was-shown")
    await scenario.item("newly-found")
    result = await scenario.service().retrieve(
        READ, references("was-shown", "newly-found"), BOUNDS,
        already_shown=frozenset({"was-shown"}),
    )
    assert result.status == "ok"
    assert [(row.graph_id, row.already_shown) for row in result.rows] == [
        ("was-shown", True), ("newly-found", False),
    ]
    assert result.new_count == 1


async def test_as_of_hides_later_registration_and_reads_revision_then_in_force(scenario) -> None:
    await scenario.claim("then-claim")
    at = await scenario.now()
    await scenario.graph.revise(CLAIM, claim_values("now-claim", replaces="then-claim"))
    await scenario.claim("later-claim")
    service = scenario.service()
    current = await service.retrieve(READ, references("then-claim", "later-claim"), BOUNDS)
    assert [row.graph_id for row in current.rows] == ["now-claim", "later-claim"]
    old = await service.retrieve(READ, references("then-claim", "later-claim"), BOUNDS, as_of=at)
    assert old.status == "ok"
    assert [(row.graph_id, row.state, row.content) for row in old.rows] == [
        ("then-claim", "live", {"text": "then-claim"}),
    ]


async def test_as_of_marks_tombstoned_content_unavailable_without_returning_it(scenario) -> None:
    await scenario.item("pruned-item")
    at = await scenario.now()
    async with scenario.engine.begin() as conn:
        await tombstone_items(conn, MESSAGES, MESSAGES.c.graph_id == "pruned-item")
    service = scenario.service()
    live = await service.retrieve(READ, references("pruned-item"), BOUNDS)
    assert live.status == "nothing_found"
    old = await service.retrieve(READ, references("pruned-item"), BOUNDS, as_of=at)
    assert (old.status, old.cause) == ("unavailable", "tombstoned_since")
    assert [(row.graph_id, row.unavailable, row.content) for row in old.rows] == [
        ("pruned-item", "tombstoned_since", None),
    ]


async def test_a_taken_back_stay_costs_only_itself_and_names_the_cause(scenario) -> None:
    stay = await _taken_back_stay(scenario)
    scenario.policy = Policy(tuple(
        replace(room, location=room.primary_id == ROOM) for room in scenario.policy.rooms()))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "fixture-circle"),
    ))
    await scenario.claim("belief")
    await scenario.item("evidence")
    await write_edge(scenario, "belief", stay, "cites")
    await write_edge(scenario, "belief", "evidence", "cites")
    await intention(scenario, "settled", state="ended", ending="achieved", ended_at=AT)
    await write_edge(scenario, "settled", stay, "rests_on")
    service = scenario.service()
    # Reached, or only named by a row that is: the same answer.
    for depth in (1, 0):
        result = await service.retrieve(
            READ, references("belief", "settled"), replace(BOUNDS, depth=depth))
        assert (result.status, result.cause) == ("partial", "aggregate_input_revoked")
        rows = {row.graph_id: row for row in result.rows}
        assert rows.keys() - {"evidence"} == {"belief", "settled"}
        assert result.new_count == len(rows)
        assert rows["belief"].evidence == (EvidenceHandle("evidence"),)
        assert rows["settled"].references == (RetrievedReference("rests on", withheld=True),)
        assert stay not in repr(result)
    alone = await service.retrieve(READ, references(stay), replace(BOUNDS, depth=0))
    assert (alone.status, alone.cause, alone.rows) == (
        "unavailable", "aggregate_input_revoked", ())


async def test_statement_error_is_unavailable(scenario) -> None:
    await scenario.item("fixture-item")
    service = scenario.service()
    good = await service.retrieve(READ, references("fixture-item"), BOUNDS)
    assert good.status == "ok"

    def refuse_seed(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT registry.id, registry.table_name"):
            raise sa.exc.OperationalError(statement, parameters, RuntimeError("fixture statement"))

    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", refuse_seed)
    try:
        bad = await service.retrieve(READ, references("fixture-item"), BOUNDS)
    finally:
        sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", refuse_seed)
    assert (bad.status, bad.cause, bad.rows) == ("unavailable", "statement_failed", ())
