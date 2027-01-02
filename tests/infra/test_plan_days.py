"""A plan that says its day, on real Postgres: as reflection writes and moves it, as the list and
what is coming tell of it, and as stored plans are given it. The notes are generated."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from nora.app import end_situations_cli
from nora.app.date_plans_cli import apply
from nora.domain.api import ReadOutcome
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION
from nora.memory import wire
from nora.memory.adapters.graph_clock import _unpublished_expiry
from nora.memory.adapters.threads_api import _to_item
from tests.builders import HONG_KONG
from tests.infra.managed_member_access import claims_page
from tests.infra.test_graph_propose import about, claim_payload, propose, wake_scope
from tests.infra.test_graph_threads import GROUP_KEY, ROOM, UNIT, A, B, _Graph, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_retrieval_scope import OTHER_ROOM

# One moment for all that is asked here, so that a run over midnight has one day.
NOW = datetime.now(HONG_KONG)
TODAY = NOW.date()
DAY, NEXT = TODAY + timedelta(days=3), TODAY + timedelta(days=4)


def _start(day) -> datetime:
    return datetime.combine(day, datetime.min.time(), HONG_KONG)


def _end(day) -> datetime:
    return datetime.combine(day, datetime.max.time(), HONG_KONG)


async def _plan(world, key: str, title: str, **fields) -> str:
    await world.scenario.claim(key, **{
        "part": "situation", "sort": "plan", "exposure": "external", "origin_room": GROUP_KEY,
        "title": title, "content": {"text": f"A note on: {title}"},
        "asserted_at": NOW, "lineage": Lineage.of({ROW: (message(GROUP_KEY),)}).to_json(),
        **fields})
    return key


async def _threads(world, viewer: str = A, **asked) -> list:
    read = await _reads(_Graph(world.scenario), clock=lambda: NOW).list_threads(
        viewer, unit=UNIT, **asked)
    assert read.outcome is ReadOutcome.OK and read.payload.complete, read
    return [_to_item(thread) for thread in read.payload.items]


async def _coming(world, viewer: str = A) -> list:
    return [thread.title or thread.text
            for thread in await _threads(world, viewer, since=_start(TODAY))]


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


async def test_a_revision_keeps_the_part_of_day_whatever_zone_counts_the_support(scenario):
    await scenario.item("observed-source")
    await scenario.entity("entity-ann", pointer_kind="identity", pointer_ref=A)
    await scenario.claim(
        "claim:dinner", part="situation", sort="plan", title="Dinner", valid_from=_start(DAY),
        valid_to=_end(DAY), part_of_day="evening", asserted_at=NOW)
    with wake_scope("observed-source", "entity-ann", "claim:dinner"):
        [told] = (await propose(scenario, [{
            **claim_payload(part="situation", sort="plan", title="Dinner", content="At Ann's.",
                            about=[about("entity-ann")]),
            "op": "revise", "base": "claim:dinner"}],
            counted_by=ZoneInfo("America/New_York")))["operations"]
        assert told["status"] == "admitted", told
    row = (await _claims(scenario))[told["id"]]
    assert (row["valid_from"], row["part_of_day"]) == (_start(DAY), "evening")


async def test_the_list_and_what_is_coming_tell_a_plans_day_until_it_is_over(world):
    await _plan(world, "claim:dinner", "Dinner", valid_from=_start(DAY), valid_to=_end(DAY),
                part_of_day="evening")
    await _plan(world, "claim:release", "Release 8.0.3",
                valid_from=_start(NEXT) + timedelta(hours=10), valid_to=_end(NEXT))
    await _plan(world, "claim:past", "Lunch", valid_from=_start(TODAY - timedelta(days=1)),
                valid_to=_end(TODAY - timedelta(days=1)))
    # Without an end it goes on after the day it begins, until it is quiet.
    await _plan(world, "claim:begun", "Quiz", valid_from=_start(TODAY - timedelta(days=40)),
                asserted_at=NOW - timedelta(days=41))
    await _plan(world, "claim:goes-on", "Repair", valid_from=_start(TODAY - timedelta(days=1)),
                asserted_at=NOW - timedelta(days=3))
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
    assert await _coming(world) == ["Dinner", "Breakfast after it"]


async def test_a_matter_takes_the_day_its_parts_agree_on_and_never_the_hour_of_one(world, scenario):
    dinner = await _plan(world, "claim:dinner", "Dinner", identities=[A])
    seven = _start(DAY) + timedelta(hours=19)
    for key, fields in {
        "names": {"valid_from": _start(DAY), "part_of_day": "evening", "identities": [B]},
        "table": {"valid_from": seven}, "soup": {"valid_from": _start(DAY)},
        "breakfast": {"valid_from": _start(NEXT)},
        "hidden": {"valid_from": seven - timedelta(hours=1), "identities": ["person-hidden"],
                   "origin_room": f"signal:{OTHER_ROOM}"},
    }.items():
        ends = _end(NEXT if key == "breakfast" else DAY)
        await _plan(world, f"claim:{key}", key, **{"valid_to": ends, **fields})
        if key != "breakfast":
            await world.edge(f"claim:{key}", dinner, "draws_on")
    [listed] = [t for t in await _threads(world) if t.title == "Dinner"]
    [first, second] = await _threads(world, since=_start(TODAY))
    assert (first.title, second.title) == ("Dinner", "breakfast"), "once, by its own name"
    for told in (listed, first):
        assert (told.anchor, told.event.since, told.event.date, told.event.part_of_day) == (
            dinner, None, DAY, None)
        assert {p.id for p in told.people} == {A, B}, "nobody of a part they may not see"
    page = await _reads(_Graph(scenario)).get_thread(A, thread_id=listed.id)
    assert _to_item(page.payload).event.date == DAY

    # Parts of two days settle no day, and each is then told by itself.
    await world.edge("claim:breakfast", dinner, "draws_on")
    [listed] = await _threads(world)
    assert (listed.title, listed.event) == ("Dinner", None)
    assert await _coming(world) == ["names", "soup", "table", "breakfast"]


async def test_a_matter_keeps_its_own_hour_beside_an_errand_and_is_coming_until_it_was(world):
    """The errand is over at three, and the dinner of that evening is still ahead."""
    seven, two = (_start(DAY) + timedelta(hours=hour) for hour in (19, 14))
    for key, fields in {
        "at-seven": {"valid_from": seven},
        "that-evening": {"valid_from": _start(DAY), "part_of_day": "evening"},
    }.items():
        await _plan(world, key, key, **{"valid_to": _end(DAY), **fields})
        await _plan(world, f"cake-{key}", f"Cake for {key}", valid_from=two,
                    valid_to=two + timedelta(minutes=30))
        await world.edge(f"cake-{key}", key, "draws_on")
    three = two + timedelta(hours=1)
    for asked in ({}, {"since": _start(TODAY)}, {"since": three}):
        told = {thread.title: thread.event for thread in await _threads(world, **asked)}
        assert set(told) == {"at-seven", "that-evening"}, asked
        assert told["at-seven"].since == seven
        assert (told["that-evening"].date, told["that-evening"].part_of_day,
                told["that-evening"].since) == (DAY, "evening", None)


async def test_a_plan_that_only_says_when_it_was_noted_takes_the_day_of_its_parts(world):
    noted = NOW - timedelta(hours=1)
    party = await _plan(world, "claim:party", "The party", valid_from=noted)
    begun = await _plan(world, "claim:noted-part", "Who comes", valid_from=noted)
    names = await _plan(world, "claim:names", "Names", valid_from=_start(DAY), valid_to=_end(DAY))
    [alone] = [t for t in await _threads(world) if t.title == "The party"]
    assert alone.event.since == noted, "without a better day it is told as it stands"
    for part in (begun, names):
        await world.edge(part, party, "draws_on")
    [listed] = await _threads(world)
    assert (listed.title, listed.event.date, listed.event.since) == ("The party", DAY, None)
    assert await _coming(world) == ["The party"]


async def test_a_plan_told_on_its_own_day_keeps_it_whatever_its_parts_say(world):
    """Today without an hour is stored as its first moment, which is before it was told."""
    dinner = await _plan(world, "claim:dinner", "Dinner tonight", valid_from=_start(TODAY))
    bill = await _plan(world, "claim:bill", "Settle the bill", valid_from=_start(DAY),
                       valid_to=_end(DAY))
    trip = await _plan(world, "claim:trip", "The trip", valid_from=_start(NEXT),
                       valid_to=_end(NEXT))
    meet = await _plan(world, "claim:meet", "Meet tonight to plan it", valid_from=_start(TODAY))
    for part, matter in ((bill, dinner), (meet, trip)):
        await world.edge(part, matter, "draws_on")
    told = {thread.title: thread.event.date for thread in await _threads(world)}
    assert told == {"Dinner tonight": TODAY, "The trip": NEXT}
    assert sorted(await _coming(world)) == [
        "Dinner tonight", "Meet tonight to plan it", "Settle the bill", "The trip"]


async def test_a_noted_hour_is_not_the_hour_of_a_step_of_that_day(world, scenario):
    noted = NOW - timedelta(minutes=1)
    party = await _plan(world, "claim:party", "The party", valid_from=noted)
    step = await world.intention(ROOM, content="Bring the cake", rests_on=[party])
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == step).values(
            event={"date": noted.astimezone(HONG_KONG).date().isoformat(),
                   "zone": "Asia/Hong_Kong"}))
    [listed] = await _threads(world)
    assert (listed.event.date, listed.event.since) == (noted.astimezone(HONG_KONG).date(), None)


async def test_a_part_of_a_matter_nobody_may_see_stands_alone_in_what_is_coming(world):
    dinner = await _plan(world, "claim:dinner", "Dinner", origin_room=f"signal:{OTHER_ROOM}")
    names = await _plan(world, "claim:names", "Names", valid_from=_start(DAY), valid_to=_end(DAY))
    await world.edge(names, dinner, "draws_on")
    assert (await _coming(world), await _coming(world, B)) == (["Names"], ["Dinner"])


async def test_a_stored_plan_is_given_its_day_by_a_revision_that_can_be_taken_back(
    world, scenario, clean_pg_url, tmp_path, capsys,
):
    told = NOW - timedelta(days=60)
    dinner = await _plan(world, "claim:dinner", "Dinner", valid_to=_end(DAY), asserted_at=told)
    await world.intention(ROOM, content="Book a table", rests_on=[dinner])
    await _plan(world, "claim:dated", "Release", valid_from=_start(DAY))
    await _plan(world, "claim:over", "Lunch", valid_to=_end(TODAY - timedelta(days=1)))
    await _plan(world, "claim:question", "Who pays", sort="question")
    situations = wire.SqlOpenSituations(scenario.engine)
    assert [p.id for p in await situations.plans_without_day(NOW, 9)] == [dinner]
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
    assert dated["occurred_at"] == before["asserted_at"] == told, "it was told when it was told"
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(CLAIM.c.id).where(
            CLAIM.c.replaces == dinner, _unpublished_expiry())), "its end is still news"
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
    assert again["occurred_at"] == told

    # Cut short between its note and its write, or taken back: applied again, it is written.
    note = tmp_path / "days.applied.json"
    note.write_text(note.read_text() + json.dumps(
        {"unit": UNIT, "id": "claim:never-written", "was": dinner}) + "\n")
    assert await apply(clean_pg_url, scenario.policy, plan, back=False) == 0
    [last] = [r for r in (await _claims(scenario)).values() if r["replaces"] == again["id"]]
    assert (last["valid_from"], last["occurred_at"]) == (_start(DAY), told)


async def test_a_stored_plan_is_given_its_place_and_hour_and_keeps_its_place_when_dated_again(
    world, scenario, clean_pg_url, tmp_path,
):
    dinner = await _plan(world, "claim:dinner", "Dinner", valid_from=_start(DAY),
                         valid_to=_end(DAY))
    hall, seven = {"name": "Cedar Hall", "town": "Kyoto"}, _start(DAY) + timedelta(
        hours=19)
    plan = tmp_path / "places.json"
    plan.write_text(json.dumps({"days": [{
        "unit": UNIT, "id": dinner, "valid_from": seven.isoformat(),
        "valid_to": _end(DAY).isoformat(), "part_of_day": None, "places": [hall],
        "had_begun": _start(DAY).isoformat(), "had_end": _end(DAY).isoformat()}]}))

    async def last(back: bool) -> tuple:
        assert await apply(clean_pg_url, scenario.policy, plan, back=back) == 0
        [row] = [row for row in (await _claims(scenario)).values() if row["state"] == "live"]
        return row["id"], row["valid_from"], row["places"]

    placed, begins, places = await last(back=False)
    assert (begins, places) == (seven, [hall])
    again, _ = await wire.SqlOpenSituations(scenario.engine).dated(UNIT, placed, None)
    assert [place.to_json() for place in again.replacement.places] == [hall]
    assert (await last(back=True))[1:] == (_start(DAY), None)


async def test_an_old_question_that_was_given_an_end_and_got_it_taken_back_is_as_old_as_it_was(
    world, scenario, clean_pg_url, tmp_path,
):
    told = NOW - timedelta(days=60)
    said = Lineage.of({ROW: (message(GROUP_KEY),)}).to_json()
    question = await _plan(world, "claim:soup", "Which soup", sort="question", asserted_at=told,
                           identities=[A], lineage=said)
    going = await _plan(world, "claim:move", "The move", sort="ongoing", asserted_at=told,
                        identities=[A], lineage=said)
    plan = tmp_path / "ends.json"
    plan.write_text(json.dumps({"ends": [{"unit": UNIT, "id": key, "why": "its day has passed",
        "valid_to": (told + timedelta(days=1)).isoformat()} for key in (question, going)]}))
    for back in (False, True):
        assert await end_situations_cli.apply(clean_pg_url, scenario.policy, plan, back=back) == 0
        open_now = {row["title"] for row in (await _claims(scenario)).values()
                    if row["state"] == "live" and row["valid_to"] is None}
        assert open_now == ({"Which soup", "The move"} if back else set())
    assert await _threads(world) == [], "written to today, and quiet all the same"
    claims = await claims_page(scenario, UNIT).read(
        unit=UNIT, viewer=A, viewer_rooms=frozenset({("signal", ROOM)}))
    assert {(claim["title"], claim["asserted_at"]) for claim in claims} == {
        ("Which soup", told), ("The move", told)}
