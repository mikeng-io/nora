"""What stands in the list of threads and what belongs inside one, on real Postgres through the
member read, with generated notes: two notes of one dinner, and what was only seen or said."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from nora.domain.api import ReadOutcome
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_EXCHANGE, INTENTION
from nora.memory.adapters.matters import open_matters
from nora.memory.adapters.threads_api import _to_detail, _to_item
from nora.memory.domain.threads import thread_address
from tests.builders import HONG_KONG
from tests.infra.test_graph_threads import (
    CANARY,
    DM_A,
    DM_B,
    GROUP_KEY,
    ROOM,
    UNIT,
    A,
    B,
    _Graph,
    _reads,
    said_in,
)
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_plan_places import POINT
from tests.infra.test_situation_staleness import intention

DINNER = datetime.now(UTC) + timedelta(days=3)
SHOWN = {"part": "situation", "exposure": "external", "origin_room": GROUP_KEY}
SAID_HERE = Lineage.of({ROW: (message(GROUP_KEY),)}).to_json()


async def _note(world, key: str, title: str, sort: str | None, **fields) -> str:
    await world.scenario.claim(
        key,
        **{
            **SHOWN,
            "sort": sort,
            "title": title,
            "content": {"text": f"A note on: {title}"},
            "asserted_at": datetime.now(UTC),
            "lineage": SAID_HERE,
            **fields,
        },
    )
    return key


async def _listed(world, viewer: str = A) -> list:
    read = await _reads(_Graph(world.scenario)).list_threads(viewer, unit=UNIT)
    assert read.outcome is ReadOutcome.OK and read.payload.complete
    return [_to_item(thread) for thread in read.payload.items]


async def _opened(world, key: str, viewer: str = A):
    read = await _reads(_Graph(world.scenario)).get_thread(
        viewer, thread_id=thread_address(UNIT, key)
    )
    return _to_detail(read.payload) if read.payload is not None else None


async def test_two_notes_of_one_dinner_are_one_thread_with_the_names_inside(world):
    dinner = await _note(
        world, "claim:dinner", "Dinner on the 27th", "plan", valid_to=DINNER, identities=[A]
    )
    names = await _note(world, "claim:names", "Names for the 27th", "plan", identities=[A, B])
    bill = await _note(world, "claim:bill", "Who pays the dinner", "question")
    assert {t.title for t in await _listed(world)} == {
        "Dinner on the 27th",
        "Names for the 27th",
        "Who pays the dinner",
    }
    for part in (names, bill):
        await world.edge(part, dinner, "draws_on")
    [thread] = await _listed(world)
    assert (thread.title, thread.whose, thread.sort) == ("Dinner on the 27th", "people", "plan")
    assert {(p.title, p.sort) for p in thread.parts} == {
        ("Names for the 27th", "plan"),
        ("Who pays the dinner", "question"),
    }
    assert {person.id for person in thread.people} == {A, B}
    inside = await _opened(world, names)
    assert inside is not None and inside.title == "Names for the 27th", "a part opens by itself"


async def test_of_many_notes_of_one_matter_the_newest_of_each_sort_says_how_it_stands(world):
    dinner = await _note(world, "claim:dinner", "Dinner on the 27th", "plan", valid_to=DINNER)
    now = datetime.now(UTC)
    for key, title, sort, days, fields in (
        ("claim:names-1", "Two have said yes", "plan", 6, {}),
        ("claim:names-2", "Five have said yes", "plan", 2, {}),
        ("claim:place-1", "Where to eat", "question", 5, {}),
        ("claim:place-2", "Harbour Lane or Kiln Street", "question", 1, {}),
        ("claim:tasting", "Tasting at noon", "ongoing", 1, {"valid_to": now - timedelta(hours=1)}),
    ):
        await _note(world, key, title, sort, asserted_at=now - timedelta(days=days), **fields)
        await world.edge(key, dinner, "draws_on")
    [thread] = await _listed(world)
    assert [p.title for p in thread.parts if not p.earlier] == [
        "Harbour Lane or Kiln Street",
        "Five have said yes",
    ]
    assert [p.title for p in thread.parts if p.earlier] == [
        "Tasting at noon",
        "Where to eat",
        "Two have said yes",
    ]


async def test_a_quiet_matter_leaves_the_list_and_what_still_goes_on_under_it_does_not(world):
    now = datetime.now(UTC)
    old = {"asserted_at": now - timedelta(days=40)}
    await _note(world, "claim:old-question", "Which film", "question", **old)
    await _note(world, "claim:old-day", "Lunch last week", "plan", valid_to=now - timedelta(days=5))
    await _note(world, "claim:move", "The move", "ongoing", **old)
    await _note(world, "claim:repair", "The repair", "ongoing",
                valid_from=now - timedelta(days=20), **old)
    party = await _note(world, "claim:party", "A party some day", "plan", **old)
    hike = await _note(world, "claim:hike", "The hike", "plan", valid_to=now - timedelta(days=1))
    for key, title, main in (
        ("claim:hall", "Which hall", party),
        ("claim:costs", "Who still owes for the boat", hike),
    ):
        await _note(world, key, title, "question")
        await world.edge(key, main, "draws_on")
    assert {t.title for t in await _listed(world)} == {
        "The repair",
        "A party some day",
        "Who still owes for the boat",
    }
    page = await _opened(world, "claim:old-question")
    assert page is not None, "its address goes on to lead to it"


async def test_what_goes_on_under_a_quiet_matter_is_told_to_a_pass_as_on_the_page(world):
    now = datetime.now(UTC)
    long_ago = {"asserted_at": now - timedelta(days=40)}
    trip = await _note(world, "claim:trip", "The trip", "ongoing", **long_ago)
    flight = await _note(world, "claim:flight", "The flight", "plan", valid_from=now,
                         valid_to=DINNER, **long_ago)
    await world.edge(flight, trip, "draws_on")

    async def told() -> list[str | None]:
        async with world.scenario.engine.connect() as conn:
            return [one.title for one in await open_matters(conn, UNIT, now, 9, zone=HONG_KONG)]

    assert await told() == [t.title for t in await _listed(world)] == ["The flight"]
    await _note(world, "claim:luggage", "The luggage", "question")
    await world.edge("claim:luggage", trip, "draws_on")
    assert await told() == [t.title for t in await _listed(world)] == ["The trip"]


async def test_a_word_about_a_part_takes_up_a_matter_that_was_revised_since_it_was_hung(world):
    now = datetime.now(UTC)
    long_ago = {"asserted_at": now - timedelta(days=40)}
    first = await _note(world, "claim:trip-1", "The trip", "plan", state="superseded", **long_ago)
    await _note(world, "claim:trip-2", "The trip", "plan", state="superseded", replaces=first,
                **long_ago)
    trip = await _note(world, "claim:trip", "The trip", "plan", replaces="claim:trip-2", **long_ago)
    hotel = await _note(world, "claim:hotel", "Which hotel", "question",
                        asserted_at=now - timedelta(days=1))
    await world.edge(hotel, first, "draws_on")
    move = await _note(world, "claim:luggage", "The luggage", "ongoing", **long_ago)
    await world.edge(move, trip, "draws_on")
    [thread] = await _listed(world)
    assert (thread.anchor, [p.title for p in thread.parts]) == (
        trip, ["Which hotel", "The luggage"])
    async with world.scenario.engine.connect() as conn:
        assert [one.id for one in await open_matters(conn, UNIT, now, 9, zone=HONG_KONG)] == [trip]


async def test_a_matter_that_was_revised_many_times_leaves_the_list_whole(world):
    """Nora writes a matter anew as it goes on, so one that lasts has many revisions."""
    prior = None
    for n in range(20):
        prior = await _note(world, f"claim:trip-{n}", "The trip", "plan", state="superseded",
                            replaces=prior)
    trip = await _note(world, "claim:trip", "The trip", "plan", replaces=prior)
    # One part was hung on it at the start and one just now.
    for key, title, to in (("claim:hotel", "Which hotel", "claim:trip-0"),
                           ("claim:train", "Which train", prior)):
        await world.edge(await _note(world, key, title, "question"), to, "draws_on")
    [thread] = await _listed(world)
    assert (thread.anchor, {p.title for p in thread.parts}) == (
        trip, {"Which hotel", "Which train"})


async def test_what_another_says_directly_changes_nothing_in_the_list_of_a_member(world, scenario):
    now = datetime.now(UTC)
    long_ago = {"asserted_at": now - timedelta(days=40)}
    direct = {"origin_room": said_in(DM_B), "identities": [B]}
    for key in ("trip", "move"):
        await _note(world, f"claim:{key}", key, "plan", **long_ago)
    await _note(world, "claim:unsorted", "unsorted", None, **long_ago)
    await _note(world, "claim:hotel", "Which hotel", "question", **direct)
    await world.edge("claim:hotel", "claim:trip", "draws_on")
    for key in ("move", "unsorted"):
        await intention(scenario, f"direct-{key}", exposure="external", owed_to=B, **direct)
        await world.edge(f"direct-{key}", f"claim:{key}", "rests_on")
    assert [t.title for t in await _listed(world)] == []
    assert {"trip", "move"} <= {t.title for t in await _listed(world, B)}


async def test_what_was_only_seen_or_said_is_in_no_list_and_has_no_page(world):
    for key, title in (
        ("claim:reels", "Forwarded reels"),
        ("claim:tip", "An app somebody likes"),
        ("claim:scam", "A story about a scam"),
    ):
        await _note(world, key, title, "noticed")
        assert await _opened(world, key) is None
    # A row from before there were sorts: only what is still ahead stays in the list.
    await _note(world, "claim:old-reels", "Older reels", None)
    await _note(world, "claim:old-trip", "Trip in May", None, valid_to=DINNER)
    assert [t.title for t in await _listed(world)] == ["Trip in May"]


async def test_an_intention_that_rests_on_a_matter_is_its_next_step(world, scenario):
    dinner = await _note(world, "claim:dinner", "Dinner on the 27th", "plan", valid_to=DINNER)
    step = await world.intention(ROOM, content="Book a table", rests_on=[dinner], owed_to=A)
    below = await world.intention(ROOM, content="Ask the other place", serves=[step])
    alone = await world.intention(ROOM, content="Water the plants")
    listed = {t.anchor: t for t in await _listed(world)}
    assert {key: t.whose for key, t in listed.items()} == {dinner: "people", alone: "nora"}
    assert {(n.id, n.thread) for n in listed[dinner].next} == {
        (step, thread_address(UNIT, step)),
        (below, None),
    }
    page = await _opened(world, step)
    assert page is not None and page.stoppable, "a person can stop only what they can find"


async def test_a_step_only_another_may_see_changes_nothing_for_the_viewer(world, scenario):
    trip = await _note(world, "claim:trip", "Trip in May", "ongoing")
    before = [t.model_dump() for t in await _listed(world)]
    await world.intention(DM_B, content="Book my flight", rests_on=[trip])
    assert [t.model_dump() for t in await _listed(world)] == before
    await world.intention(ROOM, content="Book the boat", rests_on=[trip])
    [thread] = await _listed(world)
    assert [n.text for n in thread.next] == ["Book the boat"], "one of the room does change it"


async def test_nothing_is_hidden_by_a_ring_or_by_a_matter_that_is_over(world, scenario):
    first = await _note(world, "claim:first", "First", "plan")
    second = await _note(world, "claim:second", "Second", "plan")
    await world.edge(first, second, "draws_on")
    await world.edge(second, first, "draws_on")
    over = await _note(
        world, "claim:over", "Over", "plan", valid_to=datetime.now(UTC) - timedelta(days=1)
    )
    third = await _note(world, "claim:third", "Third", "question")
    await world.edge(third, over, "draws_on")
    assert {t.title for t in await _listed(world)} == {"First", "Second", "Third"}


async def test_a_matter_takes_place_when_its_step_says(world, scenario):
    dinner = await _note(world, "claim:dinner", "Dinner on the 27th", "plan")
    at = DINNER.replace(microsecond=0)
    step = await world.intention(ROOM, content="Keep the evening", rests_on=[dinner])
    async with scenario.engine.begin() as conn:
        await conn.execute(
            sa.update(INTENTION)
            .where(INTENTION.c.id == step)
            .values(event={"since": at.isoformat(), "places": []})
        )
    [thread] = await _listed(world)
    assert thread.anchor == dinner and thread.event is not None and thread.event.since == at


async def test_what_a_thread_comes_from_is_single_messages_by_person_room_and_time(world, scenario):
    """A stretch of talk is given message by message, never as one text; the newest first; a
    count, a direct room's words and what was taken back are left out."""
    earlier = datetime.now(UTC) - timedelta(hours=2)
    await scenario.exchange(
        "talk",
        "Dinner on the 27th?",
        person=A,
        at=earlier,
        origin_room=GROUP_KEY,
        exposure="external",
    )
    await world.message("answer", "I am in", person=B)
    async with scenario.engine.begin() as conn:  # as an exchange is written now
        await conn.execute(sa.update(EDGE).values(exposure="external"))
        await conn.execute(sa.update(GRAPH_EXCHANGE).values(origin_room=GROUP_KEY))
    await world.edge("talk", "answer", "cites")
    await scenario.item(
        "direct", "My own words", room=DM_A, dm=True, person=A, origin_room=said_in(DM_A)
    )
    await scenario.item("taken-back", "Not this", person=A, hidden_at=1)
    await scenario.claim(
        "belief",
        **{**SHOWN, "part": "fact"},
        title="Harbour Lane seats eight",
        content={"text": "It seats eight."},
        identities=[A],
    )
    dinner = await _note(world, "claim:dinner", "Dinner on the 27th", "plan")
    for source in ("talk", "answer", "direct", "taken-back"):
        await world.edge(dinner, source, "cites")
    await world.edge(dinner, "belief", "draws_on")
    thread = await _opened(world, dinner)
    said = [
        (row.form, row.text, row.by.id if row.by else None, row.room.name if row.room else None)
        for row in thread.rests_on
        if row.form == "message"
    ]
    assert said == [
        ("message", "I am in", B, "Friday crew"),
        ("message", "Dinner on the 27th?", A, "Friday crew"),
    ]
    assert [(row.form, row.title) for row in thread.rests_on if row.form != "message"] == [
        ("fact", "Harbour Lane seats eight")
    ]


async def test_a_thread_tells_where_its_plan_is_and_never_where_a_home_is(world):
    found = {"name": "Cedar Hall", "town": "Kyoto", "looked_up": True,
             "point": list(POINT)}
    at = datetime.now(UTC) + timedelta(days=3)
    await _note(world, "claim:dinner", "Dinner", "plan", valid_from=at,
                places=[found, {"name": "at Ada's", "town": CANARY}])
    await _note(world, "claim:open", "Lunch", "plan", places=[
        found, {**found, "circle": "not theirs", "place": "p9"}])
    dinner, lunch = sorted(await _listed(world), key=lambda thread: thread.title)
    assert [place.model_dump() for place in dinner.event.places] == [
        {"id": None, "name": "Cedar Hall", "words": "Cedar Hall Kyoto",
         "point": {"lat": POINT[0], "lng": POINT[1]}},
        {"id": None, "name": "at Ada's", "words": None, "point": None}]
    assert dinner.event.since == at
    assert (lunch.event.since, lunch.event.date, len(lunch.event.places)) == (None, None, 2)
    hidden = lunch.event.places[1]
    assert (hidden.id, hidden.point, hidden.words) == (None, None, None)
