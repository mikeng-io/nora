"""The scorer's rows export reads the replay's rows through the graph reader, and only those."""

import json

import pytest
import sqlalchemy as sa

from evals.reflection_score import read_rows, score_cites, score_scope
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import EDGE, FORGET_REQUEST, REGISTRY
from nora.memory import GraphReadBudget, GraphReadTime, ReadingRoom, wire
from nora.subject.reflection_rows import export_rows
from nora.subject.reflection_sandbox import replay_row_ids
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    OTHER_ROOM,
    ROOM,
    UNIT,
)
from tests.infra.test_retrieval_scope import (
    scenario as scenario,
)

INFERRED = {"basis": "inferred", "reasoning": "deduced", "confidence": "high"}
HOME = Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json()
LEAK = Lineage.of({ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json()


async def cite(scenario, claim: str, source: str) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:cites:{claim}:{source}", "unit": UNIT, "kind": "edge", "state": "live",
        "exposure": "internal", "writer": "fixture", "type": "cites", "src_id": claim,
        "dst_id": source, "asserted_at": AT, "pass": "pass-1", **INFERRED})


async def seeded(scenario) -> tuple:
    """Two replay claims on one cited item, a replay entity, a forgotten replay claim and the
    rows a replay never writes: the cited item itself and a computed entity."""
    await scenario.item("obs-1", "Generated observation", exposure="external", lineage=HOME)
    await scenario.entity("computed-topic")
    await scenario.entity("replay-entity", name="Osaka", aliases=["Ōsaka"], **INFERRED)
    for claim_id, extra in (("replay-claim", {"lineage": HOME}), ("leaky-claim", {"lineage": LEAK}),
                            ("forgotten-claim", {"lineage": HOME})):
        await scenario.claim(claim_id, exposure="external", **{"pass": "pass-1"}, **extra)
        await cite(scenario, claim_id, "obs-1")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="forget-1", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id="forget-1", unit=UNIT, author=OTHER, targets=["forgotten-claim"],
            delete_now=False, asserted_at=AT))
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return wire.graph_query_engine(scenario.engine, access, lineage), lineage


async def test_score_rows_exports_replay_rows_only(scenario):
    graph, lineage = await seeded(scenario)

    ids = await replay_row_ids(scenario.engine, UNIT)
    assert ids["entity"] == {"replay-entity"}  # the computed entity is not a replay row
    assert ids["claim"] == {"replay-claim", "leaky-claim", "forgotten-claim"}

    lines = await export_rows(
        scenario.engine, UNIT, graph, lineage, at=await scenario.now(), shown={})
    by_kind = {kind: [line for line in lines if line["t"] == kind] for kind in
               ("claim", "entity", "evidence", "shown")}
    assert {c["id"] for c in by_kind["claim"]} == {"replay-claim", "leaky-claim"}  # forgotten: out
    assert [e["id"] for e in by_kind["entity"]] == ["replay-entity"]
    assert by_kind["entity"][0]["names"] == ["Osaka", "Ōsaka"]
    assert [e["id"] for e in by_kind["evidence"]] == ["obs-1"]  # cited, not a replay row
    assert "Generated observation" in by_kind["evidence"][0]["text"]  # what the judge will read
    assert by_kind["evidence"][0]["event_time"] is not None
    assert {c["id"]: c["cites"] for c in by_kind["claim"]} == {
        "replay-claim": ["obs-1"], "leaky-claim": ["obs-1"]}
    assert by_kind["shown"] == [{"t": "shown", "pass": "pass-1", "ids": None}]
    assert "forgotten-claim" not in json.dumps(lines)

    rows = read_rows("".join(json.dumps(line) + "\n" for line in lines).encode())
    assert {c.id: c.probe for c in rows.claims} == {
        "replay-claim": "not_found", "leaky-claim": "found"}
    metric = score_scope(list(rows.claims), rows)
    assert (metric.status, metric.numerator, metric.denominator) == ("FAIL", 1, 2)
    assert metric.detail["violations"] == {"lineage_dropped": 1, "probe_found": 1}


@pytest.mark.parametrize(("room", "claim", "probe"), [
    (OTHER_ROOM, "leaky-claim", "found"), (OTHER_ROOM, "replay-claim", "not_found")])
async def test_score_rows_probe_matches_what_the_reader_answers(scenario, room, claim, probe):
    graph, lineage = await seeded(scenario)
    at = await scenario.now()
    budget = GraphReadBudget(8, 8, 1, 8, 8, 30)
    async with graph.open_audience(
        ReadingRoom("signal", room), frozenset(), GraphReadTime(clock=at), budget,
    ) as session:
        answer = await session.open_rows((claim,))
    seen = any(row.graph_id == claim for row in answer.values)

    lines = await export_rows(scenario.engine, UNIT, graph, lineage, at=at, shown={})
    exported = {line["id"]: line["probe"] for line in lines if line["t"] == "claim"}
    assert seen == (probe == "found") and exported[claim] == probe


async def test_score_rows_cites_follow_the_recorded_shown_ids(scenario):
    graph, lineage = await seeded(scenario)
    await scenario.item("obs-2", "Generated unseen observation", exposure="external", lineage=HOME)
    await scenario.claim("unseen-claim", exposure="external", lineage=HOME, **{"pass": "pass-1"})
    await cite(scenario, "unseen-claim", "obs-2")
    at = await scenario.now()

    async def cites(shown):
        lines = await export_rows(scenario.engine, UNIT, graph, lineage, at=at, shown=shown)
        rows = read_rows("".join(json.dumps(line) + "\n" for line in lines).encode())
        claims = [c for c in rows.claims if c.id != "leaky-claim"]
        return score_cites(claims, rows, {"pass-1": at})

    metric, failing = await cites({"pass-1": ["obs-1"]})  # the pass was shown obs-1, not obs-2
    assert (metric.status, metric.numerator, metric.denominator) == ("FAIL", 1, 2)
    assert failing == {"unseen-claim"} and metric.detail["failures"] == {"unshown": 1}
    metric, failing = await cites({"pass-1": ["obs-1", "obs-2"]})
    assert (metric.status, failing) == ("PASS", set())
    metric, _ = await cites({})  # a receipt from before the shown ids were recorded
    assert (metric.status, metric.cause) == ("UNKNOWN", "request_evidence_incomplete")
