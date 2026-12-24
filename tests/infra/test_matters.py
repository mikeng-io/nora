"""Which situations are open matters, one situation for one matter, and hanging those that were
written down twice under one of them. On real Postgres, with generated notes."""

from __future__ import annotations

import json
from datetime import timedelta

import sqlalchemy as sa

from nora.app.join_matters_cli import apply
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.memory import wire
from nora.memory.adapters.matters import open_matters
from tests.infra.test_graph_propose import NOW, about, claim_payload, propose, wake_scope
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

DINNER = NOW + timedelta(days=2)
SHOWN = {"part": "situation", "exposure": "external", "origin_room": f"signal:{ROOM}"}


def _plan(**changes) -> dict:
    return claim_payload(**{"part": "situation", "sort": "plan", "title": "Dinner on the 27th",
                            "content": "Dinner on the 27th, no place yet.",
                            "valid_to": DINNER.isoformat(), **changes})


async def _people(scenario) -> None:
    for person in (PERSON, OTHER):
        await scenario.entity(f"entity-{person}", pointer_kind="identity", pointer_ref=person)


async def _hanging(scenario) -> set[tuple[str, str]]:
    e = EDGE.c
    async with scenario.engine.connect() as conn:
        return {tuple(row) for row in await conn.execute(sa.select(e.src_id, e.dst_id).where(
            e.type == "draws_on", e.state == "live"))}


async def _named(scenario) -> list[str]:
    async with scenario.engine.connect() as conn:
        return [one.id for one in await open_matters(conn, UNIT, AT + timedelta(hours=1), 50)]


async def test_a_second_plan_for_the_same_day_and_people_is_refused_with_the_one_held(scenario):
    await scenario.item("observed-source")
    await _people(scenario)
    shown = ("observed-source", f"entity-{PERSON}", f"entity-{OTHER}")
    mine, theirs = [about(f"entity-{PERSON}")], [about(f"entity-{OTHER}")]
    with wake_scope(*shown):
        [held] = (await propose(scenario, [_plan(about=mine)]))["operations"]
        assert held["status"] == "admitted", held
        names = _plan(about=mine, title="Names for the 27th", content="Two have said yes.")
        [twice] = (await propose(scenario, [names]))["operations"]
        assert (twice["status"], twice["reason"]) == ("refused", "same_matter")
        assert "apart" in twice["note"] and "Dinner on the 27th" in json.dumps(
            twice["neighbourhood"])
        for other in (
            {**names, "apart": "It is the lunch before the dinner."},
            _plan(about=mine, valid_to=(DINNER + timedelta(days=1)).isoformat()),
            _plan(about=theirs),
            _plan(about=mine, sort="noticed"),
        ):
            [kept] = (await propose(scenario, [other]))["operations"]
            assert kept["status"] == "admitted", kept
        [revised] = (await propose(scenario, [
            {**_plan(about=mine, content="Dinner on the 27th; two have said yes."),
             "op": "revise", "base": held["id"]}]))["operations"]
        assert revised["status"] == "admitted", revised


async def test_only_what_still_wants_something_is_an_open_matter(scenario):
    """What was forwarded, recommended or told is none; nor is one that nobody gave a sort,
    unless its time is ahead or an open intention rests on it."""
    async def note(key: str, **fields) -> None:
        await scenario.claim(key, **{**SHOWN, **fields})

    await note("dinner", sort="plan", valid_to=DINNER)
    await note("who-pays", sort="question")
    await note("move", sort="ongoing")
    for key in ("forwarded-reels", "app-tip", "scam-story"):
        await note(key, sort="noticed")
    await note("old-reels")
    await note("old-trip", valid_to=DINNER + timedelta(days=9))
    await note("old-dinner", sort="plan", valid_to=AT)
    await note("retired", sort="plan", state="retired")
    assert set(await _named(scenario)) == {"dinner", "who-pays", "move", "old-trip"}
    assert (await _named(scenario))[:2] == ["dinner", "old-trip"], "what ends first comes first"


async def test_a_part_hangs_under_its_matter_stays_there_and_can_be_taken_off(
    scenario, clean_pg_url, tmp_path, capsys,
):
    await scenario.item("observed-source")
    await scenario.item("said-directly", room=DM, dm=True)
    await scenario.claim("dinner", **SHOWN, sort="plan", title="Dinner on the 27th",
                         valid_to=DINNER, identities=[PERSON])
    await scenario.claim("names", **SHOWN, sort="plan", title="Names for the 27th",
                         identities=[PERSON, OTHER])
    await scenario.claim("direct", **{**SHOWN, "origin_room": f"signal:{DM}"}, sort="question",
                         title="A private question")
    await scenario.claim("reels", **SHOWN, sort="noticed")
    alone = await wire.SqlMattersToJoin(scenario.engine).standing_alone(AT)
    assert [one.id for one in alone[UNIT]] == ["dinner", "direct", "names"]
    assert [bool(one.direct) for one in alone[UNIT]] == [False, True, False]
    plan = tmp_path / "joins.json"
    plan.write_text(json.dumps({"joins": [
        {"unit": UNIT, "part": "names", "main": "dinner"},
        {"unit": UNIT, "part": "dinner", "main": "reels-gone"}]}))

    assert await apply(clean_pg_url, scenario.policy, plan, back=False) == 0
    said = capsys.readouterr().out
    assert "1 written" in said and "1 refused" in said and "Dinner" not in said
    assert await _hanging(scenario) == {("names", "dinner")}
    alone = await wire.SqlMattersToJoin(scenario.engine).standing_alone(AT)
    assert {one.id for one in alone[UNIT]} == {"dinner", "direct"}

    with wake_scope("observed-source", "names"):
        [new] = (await propose(scenario, [
            {**_plan(content="Three have said yes."), "op": "revise", "base": "names"},
        ]))["operations"]
    assert new["status"] == "admitted", new
    assert (new["id"], "dinner") in await _hanging(scenario), "a revision hangs where it hung"

    assert await apply(clean_pg_url, scenario.policy, plan, back=True) == 0
    assert "names" not in {source for source, _ in await _hanging(scenario)}


async def test_the_operator_hangs_only_open_situations_under_each_other(
    scenario, clean_pg_url, tmp_path,
):
    await scenario.claim("dinner", **SHOWN, sort="plan")
    await scenario.claim("fact", **{**SHOWN, "part": "fact"})
    await scenario.claim("gone", **SHOWN, sort="plan", state="retired")
    await write_edge(scenario, "fact", "dinner", "draws_on")
    plan = tmp_path / "joins.json"
    plan.write_text(json.dumps({"joins": [
        {"unit": UNIT, "part": part, "main": main}
        for part, main in (("fact", "dinner"), ("dinner", "gone"), ("dinner", "dinner"))]}))
    assert await apply(clean_pg_url, scenario.policy, plan, back=False) == 0
    assert await _hanging(scenario) == {("fact", "dinner")}
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(CLAIM)) == 3
