"""An old situation given its end on real Postgres: by a revision, as it was, and back again."""

from __future__ import annotations

import json
from datetime import timedelta

import sqlalchemy as sa

from nora.agent.egress import LeakGuard
from nora.app.end_situations_cli import apply
from nora.doctrine.loader import Doctrine
from nora.domain.ticks import due_tick_of_at
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_STIMULUS, INTENTION
from nora.memory import wire
from nora.memory.adapters.graph_clock import SqlDueSchedules, next_clock_publication
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import CreateClaim, PassContext, Revise, Scope
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_graph_propose import about, claim_payload, propose, topic, wake_scope
from tests.infra.test_retrieval_scope import AT, OTHER, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

OVER = AT + timedelta(days=1)
#: What a revision must leave as it was.
KEPT = ("content", "part", "title", "summary", "reasoning", "confidence", "exposure",
        "origin_room", "identities", "lineage", "valid_from", "basis", "state")


async def _claims(scenario) -> dict:
    async with scenario.engine.connect() as conn:
        rows = (await conn.execute(sa.select(CLAIM))).mappings().all()
        return {row["id"]: row for row in rows}


async def _links(scenario, claim: str) -> set[tuple]:
    e = EDGE.c
    async with scenario.engine.connect() as conn:
        return {tuple(row) for row in await conn.execute(sa.select(
            e.type, e.dst_id, e.basis, e.reasoning, e.confidence,
        ).where(e.src_id == claim, e.state == "live"))}


async def _wakes(scenario) -> int:
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_STIMULUS))


async def _situation(scenario) -> str:
    """A release that was told of, as the reflection writes one."""
    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        told = await propose(scenario, [topic("release"), claim_payload(
            part="situation", content="The release went out on 14 March.", reasoning="told",
            title="Release 8.0.3", summary="It went out.", about=[about("release")])])
    assert told["status"] == "ok", told
    [claim] = await _claims(scenario)
    return claim


def _plan(tmp_path, *ids):
    path = tmp_path / "ends.json"
    path.write_text(json.dumps({"ends": [
        {"unit": UNIT, "id": id_, "valid_to": OVER.isoformat(), "why": "its day has passed"}
        for id_ in ids]}))
    return path


async def _open(scenario) -> tuple[list[str], int]:
    held, hung = await wire.SqlOpenSituations(scenario.engine).without_end(
        await scenario.now() + timedelta(days=1), 100)
    return [one.id for one in held], hung


async def test_an_end_is_a_revision_that_changes_nothing_else_and_can_be_taken_back(
    scenario, clean_pg_url, tmp_path, capsys,
):
    was = await _situation(scenario)
    await scenario.claim("concluded")
    await write_edge(scenario, "concluded", was, "draws_on")
    before, links, wakes = (await _claims(scenario))[was], await _links(scenario, was), (
        await _wakes(scenario))
    plan = _plan(tmp_path, was)

    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=False) == 0
    claims = await _claims(scenario)
    [dated] = [row for row in claims.values() if row["replaces"] == was]
    assert claims[was]["state"] == "superseded" and dated["valid_to"] == OVER
    assert {name: dated[name] for name in KEPT} == {name: before[name] for name in KEPT}
    assert dated["occurred_at"] == before["asserted_at"], "it was told when it was told"
    assert await _links(scenario, dated["id"]) == links
    assert (dated["writer"], dated["occasion"]) == ("operator", "operator")
    assert await _open(scenario) == ([], 0)

    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=False) == 0
    assert len(await _claims(scenario)) == len(claims), "a plan applied again writes nothing"

    now = await scenario.now()
    await SqlDueSchedules(scenario.engine).publish_due(due_tick_of_at(now))
    async with scenario.engine.connect() as conn:
        assert await next_clock_publication(conn, UNIT) is None
    assert await _wakes(scenario) == wakes, "no pass is woken to look into what is long over"

    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=True) == 0
    claims = await _claims(scenario)
    [again] = [row for row in claims.values() if row["replaces"] == dated["id"]]
    assert again["valid_to"] is None
    assert {name: again[name] for name in KEPT} == {name: before[name] for name in KEPT}
    assert again["occurred_at"] == before["asserted_at"]
    assert await _open(scenario) == ([again["id"]], 0)
    assert "release went out" not in capsys.readouterr().out

    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=False) == 0
    [last] = [r for r in (await _claims(scenario)).values() if r["replaces"] == again["id"]]
    assert last["valid_to"] == OVER, "what was taken back can be applied again"


async def test_one_an_open_intention_hangs_on_is_left_alone(
    scenario, clean_pg_url, tmp_path, capsys,
):
    await scenario.claim("earlier", part="situation", state="superseded")
    await scenario.claim("awaited", part="situation", replaces="earlier")
    await scenario.graph.create(INTENTION, {
        "id": "follow-up", "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "exposure": "internal", "writer": "fixture", "asserted_at": AT,
        "form": "achieve", "owner": "nora", "owed_to": "nora", "content": "Look into it",
        "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
        "done_when": {"kind": "x"},
    })
    await write_edge(scenario, "follow-up", "earlier", "rests_on")
    assert await _open(scenario) == ([], 1)
    assert await apply(
        clean_pg_url, scenario.policy, _plan(tmp_path, "awaited"), zone=HONG_KONG, back=False) == 0
    assert "1 changed since, left as it is" in capsys.readouterr().out
    assert (await _claims(scenario))["awaited"]["state"] == "live"


async def test_only_live_situations_without_an_end_are_looked_at(scenario):
    shown = {"part": "situation"}
    await scenario.claim("over", **shown, valid_to=OVER)
    await scenario.claim("fact")
    await scenario.claim("retired", **shown, state="retired")
    await scenario.claim("operator", **{**shown, "exposure": "operator"})
    await scenario.claim("theirs", **shown, identities=[OTHER])
    await scenario.claim("open", **shown, origin_room=ROOM, identities=[PERSON])
    held, _ = await wire.SqlOpenSituations(scenario.engine).without_end(
        AT + timedelta(days=1), 100)
    assert {one.id for one in held} == {"theirs", "open"}
    assert len({one.audience for one in held}) == 2
    assert await wire.SqlOpenSituations(scenario.engine).without_end(AT, 100) == ((), 0)


async def test_the_operator_dates_situations_alone(scenario):
    await scenario.claim("held")
    service = wire.admission(
        scenario.engine, scenario.persons, scenario.policy,
        LeakGuard(Doctrine((), "", "", "", "", 0), ""), content_checks=False,
        room_slots=FakeRoomSlots({}), zone=HONG_KONG)
    revision = Revise(base="held", replacement=CreateClaim(
        id="claim:new", basis="inferred", scope=Scope(UNIT, exposure=None), reasoning="deduced",
        confidence="high", part="fact", content={"text": "held"}, valid_to=OVER))
    operator = PassContext(
        UNIT, None, False, "operator", "operator", "operator:generated", *[""] * 8)
    result = await service.admit((revision,), operator, ("held",))
    assert result.outcomes == (Refusal("occasion_basis", "basis"),)
