"""A plan that says its day, on real Postgres: as reflection writes and moves it, as the list and
what is coming tell of it, and as stored plans are given it. The notes are generated."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from nora.app.date_plans_cli import apply
from nora.domain.api import ReadOutcome
from nora.domain.prompt import HKT
from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION
from nora.memory import wire
from nora.memory.adapters.threads_api import _to_item
from tests.infra.test_graph_propose import about, claim_payload, propose, wake_scope
from tests.infra.test_graph_threads import GROUP_KEY, ROOM, UNIT, A, _Graph, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world

TODAY = datetime.now(HKT).date()
DAY, NEXT = TODAY + timedelta(days=3), TODAY + timedelta(days=4)


def _start(day) -> datetime:
    return datetime.combine(day, datetime.min.time(), HKT)


def _end(day) -> datetime:
    return datetime.combine(day, datetime.max.time(), HKT)


async def _plan(world, key: str, title: str, **fields) -> str:
    await world.scenario.claim(key, **{
        "part": "situation", "sort": "plan", "exposure": "external", "origin_room": GROUP_KEY,
        "title": title, "content": {"text": f"A note on: {title}"},
        "asserted_at": datetime.now(UTC), **fields})
    return key


async def _threads(world, **asked) -> list:
    read = await _reads(_Graph(world.scenario), clock=lambda: datetime.now(UTC)).list_threads(
        A, unit=UNIT, **asked)
    assert read.outcome is ReadOutcome.OK and read.payload.complete, read
    return [_to_item(thread) for thread in read.payload.items]


async def _coming(world) -> list:
    return [thread.title or thread.text for thread in await _threads(world, since=_start(TODAY))]


async def _claims(scenario) -> dict:
    async with scenario.engine.connect() as conn:
        return {row["id"]: row for row in (await conn.execute(sa.select(CLAIM))).mappings()}


async def test_reflection_gives_a_plan_its_day_and_a_revision_moves_it(scenario):
    await scenario.item("observed-source")
    await scenario.entity("entity-ann", pointer_kind="identity", pointer_ref=A)
    said = claim_payload(
        part="situation", sort="plan", title="Dinner", content="Dinner, no place yet.",
        about=[about("entity-ann")], valid_from=DAY.isoformat(), valid_to=DAY.isoformat(),
        part_of_day="evening")
    with wake_scope("observed-source", "entity-ann"):
        told = await propose(scenario, [said])
        [held] = told["operations"]
        assert held["status"] == "admitted", held
        row = (await _claims(scenario))[held["id"]]
        assert (row["valid_from"], row["valid_to"], row["part_of_day"]) == (
            _start(DAY), _end(DAY), "evening")
        hour = f"{NEXT}T19:30+08:00"
        [moved] = (await propose(scenario, [{
            **said, "op": "revise", "base": held["id"], "valid_from": hour,
            "valid_to": NEXT.isoformat()}]))["operations"]
        assert moved["status"] == "admitted", moved
    row = (await _claims(scenario))[moved["id"]]
    assert (row["valid_from"], row["valid_to"], row["part_of_day"]) == (
        datetime.fromisoformat(hour), _end(NEXT), None)


async def test_the_list_and_what_is_coming_tell_a_plans_day_until_it_is_over(world):
    await _plan(world, "claim:dinner", "Dinner", valid_from=_start(DAY), valid_to=_end(DAY),
                part_of_day="evening")
    await _plan(world, "claim:release", "Release 8.0.3",
                valid_from=_start(NEXT) + timedelta(hours=10), valid_to=_end(NEXT))
    await _plan(world, "claim:past", "Lunch", valid_from=_start(TODAY - timedelta(days=1)),
                valid_to=_end(TODAY - timedelta(days=1)))
    # Without an end it is past once its day is, unless it was spoken of since.
    await _plan(world, "claim:begun", "Quiz", valid_from=_start(TODAY - timedelta(days=1)),
                asserted_at=datetime.now(UTC) - timedelta(days=3))
    await _plan(world, "claim:goes-on", "Repair", valid_from=_start(TODAY - timedelta(days=1)))
    await _plan(world, "claim:someday", "Hike")
    await _plan(world, "claim:move", "The move", sort="ongoing", valid_from=_start(DAY))
    told = {thread.title: thread.event for thread in await _threads(world)}
    assert set(told) == {"Dinner", "Release 8.0.3", "Repair", "Hike", "The move"}
    assert (told["Dinner"].date, told["Dinner"].part_of_day, told["Dinner"].since,
            told["Dinner"].until) == (DAY, "evening", None, None)
    assert told["Release 8.0.3"].since == _start(NEXT) + timedelta(hours=10)
    assert (told["Release 8.0.3"].until, told["Hike"], told["The move"]) == (None, None, None)
    assert await _coming(world) == ["Dinner", "Release 8.0.3"]
    assert [t.title for t in await _threads(world, since=_start(NEXT), until=_end(NEXT))] == [
        "Release 8.0.3"]


async def test_one_dinner_is_coming_once(world, scenario):
    """Its other notes hang under it, and a step may hold the same event with the place."""
    dinner = await _plan(world, "claim:dinner", "Dinner", valid_from=_start(DAY),
                         valid_to=_end(DAY), part_of_day="evening")
    same = await _plan(world, "claim:names", "Names for the dinner", valid_from=_start(DAY),
                       valid_to=_end(DAY))
    after = await _plan(world, "claim:after", "Breakfast after it", valid_from=_start(NEXT),
                        valid_to=_end(NEXT))
    for part in (same, after):
        await world.edge(part, dinner, "draws_on")
    assert await _coming(world) == ["Dinner", "Breakfast after it"]

    step = await world.intention(ROOM, content="Book a table", rests_on=[dinner])

    async def says(**event) -> None:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == step).values(
                event=event))

    await says(places=[{"name": "The pier"}])
    [thread] = [t for t in await _threads(world) if t.title == "Dinner"]
    assert (thread.event.date, [p.name for p in thread.event.places]) == (DAY, ["The pier"])
    assert await _coming(world) == ["Dinner", "Breakfast after it"]
    await says(since=(_start(DAY) + timedelta(hours=19)).isoformat())
    assert await _coming(world) == ["Book a table", "Breakfast after it"]


async def test_a_stored_plan_is_given_its_day_by_a_revision_that_can_be_taken_back(
    world, scenario, clean_pg_url, tmp_path, capsys,
):
    dinner = await _plan(world, "claim:dinner", "Dinner", valid_to=_end(DAY))
    await world.intention(ROOM, content="Book a table", rests_on=[dinner])
    await _plan(world, "claim:dated", "Release", valid_from=_start(DAY))
    await _plan(world, "claim:over", "Lunch", valid_to=_end(TODAY - timedelta(days=1)))
    await _plan(world, "claim:question", "Who pays", sort="question")
    situations = wire.SqlOpenSituations(scenario.engine)
    assert [p.id for p in await situations.plans_without_day(datetime.now(UTC), 9)] == [dinner]
    before = (await _claims(scenario))[dinner]

    plan = tmp_path / "days.json"
    plan.write_text(json.dumps({"days": [{
        "unit": UNIT, "id": key, "valid_from": _start(DAY).isoformat(),
        "valid_to": _end(DAY).isoformat(), "part_of_day": "evening",
        "had_end": _end(DAY).isoformat()} for key in (dinner, "claim:dated")]}))
    assert await apply(clean_pg_url, scenario.policy, plan, back=False) == 0
    assert "1 changed since, left as it is\n  1 written" in capsys.readouterr().out
    claims = await _claims(scenario)
    [dated] = [row for row in claims.values() if row["replaces"] == dinner]
    assert (dated["valid_from"], dated["valid_to"], dated["part_of_day"]) == (
        _start(DAY), _end(DAY), "evening")
    kept = ("content", "title", "sort", "reasoning", "confidence", "exposure", "origin_room",
            "identities")
    assert {name: dated[name] for name in kept} == {name: before[name] for name in kept}
    [thread] = [t for t in await _threads(world) if t.title == "Dinner"]
    assert thread.event.date == DAY and [n.text for n in thread.next] == ["Book a table"]
    assert await apply(clean_pg_url, scenario.policy, plan, back=False) == 0
    assert len(await _claims(scenario)) == len(claims), "a plan applied again writes nothing"

    assert await apply(clean_pg_url, scenario.policy, plan, back=True) == 0
    [again] = [r for r in (await _claims(scenario)).values() if r["replaces"] == dated["id"]]
    assert (again["valid_from"], again["valid_to"], again["part_of_day"]) == (
        None, _end(DAY), None)
