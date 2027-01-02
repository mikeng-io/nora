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
from tests.builders import HONG_KONG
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
        return [one.id for one in await open_matters(conn, UNIT, AT + timedelta(hours=1), 50,
                                                     zone=HONG_KONG)]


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
        assert (twice["status"], twice.get("reason")) == ("refused", "same_matter")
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


async def test_a_matter_without_a_day_is_refused_where_one_that_sounds_like_it_is_open(scenario):
    await scenario.item("observed-source")
    await _people(scenario)
    mine, theirs = [about(f"entity-{PERSON}")], [about(f"entity-{OTHER}")]

    def note(title: str, **fields) -> dict:
        made = _plan(about=mine, title=title, content=f"Note: {title}.")
        del made["valid_to"]
        return {**made, **fields}

    with wake_scope("observed-source", f"entity-{PERSON}", f"entity-{OTHER}"):
        [held] = (await propose(scenario, [
            note("聖誕聚會安排未定", sort="question")]))["operations"]
        assert held["status"] == "admitted", held
        again = [note("聖誕聚會入名安排"), note("聖誕聚會安排", valid_to=DINNER.isoformat())]
        for twice in (await propose(scenario, again))["operations"]:
            assert (twice["status"], twice.get("reason")) == ("refused", "same_matter"), twice
        for other in (note("熱水爐維修"), note("聖誕聚會入名安排", about=theirs),
                      note("聖誕聚會入名安排", sort="noticed"),
                      note("聖誕聚會入名安排", apart="That one is the office party.")):
            [kept] = (await propose(scenario, [other]))["operations"]
            assert kept["status"] == "admitted", kept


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
    await note("names", sort="plan", valid_to=DINNER)
    await write_edge(scenario, "names", "dinner", "draws_on")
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
    alone = await wire.SqlMattersToJoin(scenario.engine, zone=HONG_KONG).standing_alone(AT)
    assert [one.id for one in alone[UNIT]] == ["dinner", "direct", "names"]
    assert [bool(one.direct) for one in alone[UNIT]] == [False, True, False]
    plan = tmp_path / "joins.json"
    plan.write_text(json.dumps({"joins": [
        {"unit": UNIT, "part": "names", "main": "dinner"},
        {"unit": UNIT, "part": "dinner", "main": "reels-gone"}]}))

    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=False) == 0
    said = capsys.readouterr().out
    assert "1 written" in said and "1 refused" in said and "Dinner" not in said
    assert await _hanging(scenario) == {("names", "dinner")}
    alone = await wire.SqlMattersToJoin(scenario.engine, zone=HONG_KONG).standing_alone(AT)
    assert {one.id for one in alone[UNIT]} == {"dinner", "direct"}

    with wake_scope("observed-source", "names"):
        [new] = (await propose(scenario, [
            {**_plan(content="Three have said yes."), "op": "revise", "base": "names"},
        ]))["operations"]
    assert new["status"] == "admitted", new
    assert (new["id"], "dinner") in await _hanging(scenario), "a revision hangs where it hung"

    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=True) == 0
    assert await _hanging(scenario) == set(), "also the link its revision took over"
    plan.write_text(json.dumps({"joins": [
        {"unit": UNIT, "part": "direct", "main": "dinner"}]}))
    for back, hanging in ((False, {("direct", "dinner")}), (True, set()),
                          (False, {("direct", "dinner")})):
        assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=back) == 0
        assert await _hanging(scenario) == hanging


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
    assert await apply(clean_pg_url, scenario.policy, plan, zone=HONG_KONG, back=False) == 0
    assert await _hanging(scenario) == {("fact", "dinner")}
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(CLAIM)) == 3


async def test_a_note_written_or_revised_with_a_copied_header_is_stored_without_it(scenario):
    await scenario.item("observed-source")
    await _people(scenario)
    header = "Do not share. Room room:ee9f4778814f. Situation, reported with high confidence. "
    note = _plan(about=[about(f"entity-{PERSON}")], title="Do not share. Dinner on the 27th",
                 summary=header + "No place yet.", content=header + "Mei looks for a place.")
    async def stored(id_: str) -> tuple:
        async with scenario.engine.connect() as conn:
            return tuple((await conn.execute(sa.select(
                CLAIM.c.title, CLAIM.c.summary, CLAIM.c.content).where(CLAIM.c.id == id_))).one())

    with wake_scope("observed-source", f"entity-{PERSON}"):
        [held] = (await propose(scenario, [note]))["operations"]
        [new] = (await propose(scenario, [
            {**note, "op": "revise", "base": held["id"]}]))["operations"]
    for id_ in (held["id"], new["id"]):
        title, summary, content = await stored(id_)
        assert (title, summary) == ("Dinner on the 27th", "No place yet.")
        assert "Mei looks for a place." in str(content) and "Do not share" not in str(content)
