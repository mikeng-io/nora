"""A reflection reads every room of the unit and where people are. What a note or an intention of it
repeats keeps the limits of where it was read, cited or not. The examples are invented."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, LiveRoom
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION, REGISTRY
from nora.infra.sql.schema import (
    MESSAGES,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
)
from nora.memory import ActAuthority, WakeClosed, act_pass
from nora.memory.domain.member_scope import MemberScope, member_permits
from nora.memory.domain.retrieval import ReadingRoom
from nora.persons import Life360Membership, Persons
from nora.policy import Policy
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_graph_propose import WAKE, claim_payload, surface
from tests.infra.test_pass_anchors import NOW, SCOPE
from tests.infra.test_pass_leftovers import opening
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, claim, observation, runner
from tests.test_room_tools import _call

CARL = "fixture-third-member"
UNIT_ITSELF = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
#: Ben, Ana and Carl; and Ben and Ana alone, where location is on.
WIDER = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON, OTHER, CARL})))
SMALL = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({PERSON, OTHER})))

LEAKS = {
    "an address": ("stay", "absent", "Ben lives at 48 Harbour Street and will miss Friday."),
    "words of a smaller group": (
        "deal", "moved", "The Orchard meeting on Friday is about us buying a company."),
    "words of a smaller group at work": (
        "layoffs", "release", "The release may slip, since the support team is dissolved in June."),
    "Chinese words of a smaller group": ("resigns", "absent", "Ben下個月辭職，所以星期五唔嚟。"),
}


@pytest.fixture
async def unit(scenario):
    here = {ROOM: frozenset({PERSON, OTHER, CARL}), OTHER_ROOM: frozenset({PERSON, OTHER})}
    scenario.policy = Policy(tuple(
        replace(room, persons=here.get(room.primary_id, room.persons),
                location=room.primary_id == OTHER_ROOM)
        for room in scenario.policy.rooms()))
    scenario.persons = replace(Persons({
        PERSON: PersonRef(PERSON, "Ben"), OTHER: PersonRef(OTHER, "Ana"),
        CARL: PersonRef(CARL, "Carl")}, {}), life360=(
            Life360Membership(PERSON, "generated-member", "generated-circle"),))
    for key, room, body in (
        ("absent", ROOM, "Ben is not coming on Friday."),
        ("moved", ROOM, "Orchard meeting moved to Friday"),
        ("release", ROOM, "The release may slip to June."),
        ("deal", OTHER_ROOM, "Project Orchard is us buying a company"),
        ("layoffs", OTHER_ROOM, "The support team is dissolved in June"),
        ("resigns", OTHER_ROOM, "我下個月辭職"),
        ("late", OTHER_ROOM, "Ben works at the harbour office every Friday until nine"),
        ("van", OTHER_ROOM, "The van leaves at 10:30"),
        ("lantern", ROOM, "I bring the brass lantern to the orchard meeting"),
    ):
        await scenario.item(key, body, room=room)
    await _stay(scenario, "48 Harbour Street")
    return scenario


async def _stay(scenario, label):
    whose = Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)}).to_json()
    ms = int(AT.timestamp() * 1000)
    shared = {
        "subject_id": PERSON, "circle_id": "generated-circle", "lat": 1.0, "lng": 2.0,
        "radius_m": 5.0, "build_lineage": whose, "unit": UNIT, "identities": [PERSON],
        "occurred_at": AT, "asserted_at": AT, "valid_from": AT, "valid_to": AT,
        "exposure": "location"}
    async with scenario.engine.begin() as conn:
        shared["build_id"] = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=ms, detail={}).returning(ROLLUP_BUILD.c.id))
        for key, table in (("place", "presence_derived_places"), ("stay", "presence_stays")):
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="aggregate", table_name=table))
        place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            **shared, graph_id="place", source_kind="unlabeled", label=label,
            place_confidence=0.8, first_seen_ts=ms - 1000, last_seen_ts=ms,
        ).returning(PRESENCE_DERIVED_PLACES.c.id))
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            **shared, graph_id="stay", person_id=PERSON, started_ts=ms - 1000, ended_ts=ms,
            fix_count=2, place_id=place))


def reflection():
    return act_pass(ActAuthority(UNIT, pass_context=replace(WAKE, room=None)))


def tools(scenario):
    scope = replace(SCOPE, room=UNIT_ITSELF)
    return {tool.tool_name: tool for tool in surface(scenario).bind(scope, NOW, lambda: None)}


async def reads(offered, *ids):
    for id_ in ids:
        assert 'status="ok"' in await _call(offered["graph_read"], id=id_, depth=0)


async def notes(offered, content, *citations):
    answer = await _call(offered["graph_propose"], operations=[claim_payload(
        content=content, title="Friday", summary=content, citations=list(citations))])
    [entry] = answer["operations"]
    assert entry["status"] == "admitted", entry
    return entry


async def says(offered, content, *citations):
    """Intend to say it to the wider group."""
    answer = await _call(offered["graph_commit"], operations=[opening(
        content=content, citations=list(citations), delivery="choose_moment",
        rooms=[f"signal:{ROOM}"],
        trigger={"kind": "time", "at": "2098-11-05T12:00:00+08:00", "zone": "Asia/Hong_Kong"})])
    return answer["operations"][0]


async def shown_in(scenario, id_):
    found = set()
    for name, room in (("wider", WIDER), ("small", SMALL), ("nora", UNIT_ITSELF)):
        result = await scenario.service().retrieve(room, references(id_), replace(BOUNDS, depth=0))
        assert result.status != "unavailable", result.cause
        found |= {name for row in result.rows if row.graph_id == id_}
    return found


@pytest.mark.parametrize("case", LEAKS)
async def test_a_note_keeps_the_limits_of_what_it_repeats_uncited(unit, case):
    closed, plain, words = LEAKS[case]
    offered = tools(unit)
    with reflection():
        await reads(offered, closed, plain)
        entry = await notes(offered, words, plain)
        assert closed in entry["note"] and "write one without it" in entry["note"]
    assert await shown_in(unit, entry["id"]) == {"small", "nora"}


async def on_carls_page(scenario, id_):
    """Whether Carl, who is in the wider group alone, may be shown an intention."""
    key = f"signal:{ROOM}"
    carl = MemberScope(unit=UNIT, viewer=CARL, viewer_ids=frozenset({CARL}), direct=False,
                       rooms=frozenset({key}), known={key: key})
    async with scenario.engine.connect() as conn:
        [row] = (await conn.execute(sa.select(INTENTION).where(INTENTION.c.id == id_))).mappings()
    return member_permits(carl, source="intention", image=dict(row), places={key: (key, None)},
                          removed=False, social_blocked=False)


@pytest.mark.parametrize("case", LEAKS)
async def test_an_intention_keeps_its_reason_and_nobody_else_reads_it(unit, case):
    closed, plain, words = LEAKS[case]
    offered = tools(unit)
    with reflection():
        await reads(offered, closed, plain)
        entry = await says(offered, f"Ask whether another day is better, because: {words}", plain)
    assert entry["status"] == "admitted" and closed in entry["note"], entry
    assert not await on_carls_page(unit, entry["id"])
    # It is still there for the turn that speaks in the wider group.
    assert "wider" in await shown_in(unit, entry["id"])


@pytest.mark.parametrize("content", [
    "Ask the group: how about Thursday instead?",
    "Ask whether the release can wait until the week after.",
])
async def test_an_intention_that_tells_nothing_of_it_is_everybodys(unit, content):
    offered = tools(unit)
    with reflection():
        await reads(offered, "late", "stay", "layoffs", "absent", "release")
        entry = await says(offered, content, "absent")
    assert entry["status"] == "admitted" and await on_carls_page(unit, entry["id"]), entry


@pytest.mark.parametrize(("ago", "closed", "words"), [
    ("Are we really buying that company?", "deal", LEAKS["words of a smaller group"][2]),
    ("Let us start at 10:30", "van", "The Orchard meeting on Friday starts at 10:30."),
])
async def test_what_a_group_said_weeks_ago_is_no_news_to_it(unit, ago, closed, words):
    """No talk was made of the line and the pass is not shown it: whatever was said counts."""
    await unit.item("weeks-ago", ago, at=AT - timedelta(weeks=5))
    offered = tools(unit)
    with reflection():
        await reads(offered, closed, "moved")
        entry = await notes(offered, words, "moved")
    assert await shown_in(unit, entry["id"]) == {"wider", "small", "nora"}


async def test_what_nora_never_sent_was_not_said(unit):
    await unit.item("unsent", "Are we really buying that company?", at=AT - timedelta(weeks=5))
    async with unit.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "unsent").values(
            is_nora=1, delivery_status="failed"))
    offered = tools(unit)
    with reflection():
        await reads(offered, "deal", "moved")
        entry = await notes(offered, LEAKS["words of a smaller group"][2], "moved")
    assert await shown_in(unit, entry["id"]) == {"small", "nora"}


async def test_a_post_is_the_whole_units_to_read(unit):
    """Clearance says who may read a row, also where its author is not in the group."""
    await unit.social("post", CARL)
    offered = tools(unit)
    with reflection():
        await reads(offered, "post", "late")
        entry = await notes(offered, "Ben is late, says a generated social item.", "late")
    assert "It says what" not in entry["note"], entry


async def test_an_earlier_note_takes_a_matter_from_nobody_who_took_part_in_it(unit):
    """Only first-hand text is a source: two notes on one matter have words in common."""
    offered = tools(unit)
    with reflection():
        await reads(offered, "late", "lantern")
        earlier = await notes(offered, "The brass lantern is an heirloom from the attic.", "late")
        assert await shown_in(unit, earlier["id"]) == {"small", "nora"}
        entry = await notes(offered, "Ana brings the heirloom from the attic.", "lantern")
    assert await shown_in(unit, entry["id"]) == {"wider", "small", "nora"}


async def test_a_line_that_a_reflection_shows_without_a_handle_counts_as_shown(unit):
    """The lines before the new ones are there to be understood and have none."""
    new = "12a" + "0" * 61
    await unit.item("older", "The purchase of the bakery is signed", room=OTHER_ROOM,
                    at=AT - timedelta(minutes=5), created_at=AT.isoformat())
    await unit.item("newer", "Good evening", room=OTHER_ROOM, created_at=AT.isoformat())
    await unit.item(new, "Ben is late on Friday.", created_at=AT.isoformat())
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_propose", {"operations": [claim_payload(
        content="Ben is late, for the bakery purchase is signed.", citations=["12a"])]})])])
    assert await runner(unit, model).run(claim(
        observation(new), replace(observation("newer"), room=OTHER_ROOM))) == WakeClosed()
    assert "The purchase of the bakery is signed" in model.prompt()
    async with unit.engine.connect() as conn:
        [stored] = (await conn.scalars(sa.select(CLAIM.c.id))).all()
    assert await shown_in(unit, stored) == {"small", "nora"}
