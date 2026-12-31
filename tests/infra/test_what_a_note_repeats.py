"""A reflection reads every room of the unit and where people are. What a note or an intention of it
repeats keeps the limits of where it was read, cited or not. The examples are invented."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.domain.graph_registration import source_lineage
from nora.domain.lineage import (
    PRESENCE,
    ROW,
    SAID,
    Lineage,
    LineageEntry,
    LiveRoom,
    message,
    said,
    split_room,
)
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.schema import (
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
)
from nora.memory import (
    ActAuthority,
    GraphReadBudget,
    GraphReadTime,
    WakeClosed,
    act_pass,
    pass_shown,
)
from nora.memory.app.admission import Stored
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.persons import Life360Membership, Persons
from nora.policy import Policy
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_graph_propose import BASIS, WAKE, about, claim_payload, surface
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
from tests.infra.test_review_admission import REVIEW, proposal
from tests.infra.test_room_busy import service, slots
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


async def notes(offered, content, *citations, **parts):
    answer = await _call(offered["graph_propose"], operations=[claim_payload(
        content=content, title="Friday", summary=content, citations=list(citations), **parts)])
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
    policy = replace(scenario.policy, _primary=UNIT)
    _, access = managed_member_access(scenario.persons, policy=policy)

    async def ask(_):
        return ViewerScopes(units=frozenset({UNIT}), rooms=frozenset({("signal", ROOM)}))

    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(policy, access=access),
        viewer_access=ask)
    budget = GraphReadBudget(
        anchors=5, candidates=5, revision_hops=1, edges=5, rows=5, seconds=10)
    async with engine.open_member(UNIT, CARL, GraphReadTime(datetime.now(UTC)), budget) as read:
        found = await read.open_rows((id_,))
    assert found.status == "ok", found
    return bool(found.values)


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


async def _withdraw(scenario, graph_id, how):
    """Take a message back: by its platform, by its person, or at once and for good."""
    c, r = MESSAGES.c, REGISTRY.c
    async with scenario.engine.begin() as conn:
        if how == "forgotten":
            await conn.execute(sa.insert(REGISTRY).values(id="request", unit=UNIT, kind="item"))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                graph_id="request", unit=UNIT, author=PERSON, targets=[graph_id],
                delete_now=False, asserted_at=AT))
        elif how == "hidden":
            await conn.execute(sa.update(MESSAGES).where(c.graph_id == graph_id).values(
                hidden_at=1))
        else:
            await conn.execute(sa.delete(MESSAGES).where(c.graph_id == graph_id))
            await conn.execute(sa.update(REGISTRY).where(r.id == graph_id).values(
                state="tombstoned", content_hash="generated", tombstoned_at=AT))


@pytest.mark.parametrize("how", ["hidden", "forgotten", "deleted"])
async def test_no_note_is_stored_that_may_repeat_what_was_taken_back_meanwhile(unit, how):
    offered = tools(unit)
    with reflection():
        await reads(offered, "deal", "moved")
        await _withdraw(unit, "deal", how)
        answer = await _call(offered["graph_propose"], operations=[claim_payload(
            content=LEAKS["words of a smaller group"][2], citations=["moved"])])
        assert [entry["status"] for entry in answer["operations"]] == ["unavailable"], answer
    async with unit.engine.connect() as conn:
        assert not (await conn.scalars(sa.select(CLAIM.c.id))).all()


async def test_what_says_nothing_needs_no_comparison(unit):
    """A line is taken back meanwhile, and a note that has nothing to do with it is retired."""
    offered = tools(unit)
    with reflection():
        await reads(offered, "deal", "absent")
        old = await notes(offered, "Ben is not coming on Friday.", "absent")
        await _withdraw(unit, "deal", "deleted")
        answer = await _call(offered["graph_propose"], operations=[{
            "op": "retire", "base": old["id"], "citations": ["absent"], **BASIS}])
        assert [entry["status"] for entry in answer["operations"]] == ["admitted"], answer


async def test_what_was_deleted_long_ago_holds_no_note_up(unit):
    """A note is still shown that cites it. Its text was not, so there is nothing to repeat."""
    offered = tools(unit)
    with reflection():
        await reads(offered, "deal")
        old = await notes(offered, "The bakery is ours.", "deal")
    await _withdraw(unit, "deal", "deleted")
    with reflection():
        for id_ in (old["id"], "moved"):
            await _call(offered["graph_read"], id=id_, depth=1)
        assert "deal" not in pass_shown()
        await notes(offered, "The Orchard meeting is on Friday.", "moved")


@pytest.mark.parametrize("how", [
    "failed", "withheld", "pending", "uncertain", "hidden", "forgotten",
])
async def test_what_nobody_may_read_there_was_not_said(unit, how):
    await unit.item("first", "Are we really buying that company?", at=AT - timedelta(weeks=5))
    if how in ("hidden", "forgotten"):
        await _withdraw(unit, "first", how)
    else:
        async with unit.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "first").values(
                is_nora=1, delivery_status=how))
    offered = tools(unit)
    with reflection():
        await reads(offered, "deal", "moved")
        entry = await notes(offered, LEAKS["words of a smaller group"][2], "moved")
    assert await shown_in(unit, entry["id"]) == {"small", "nora"}


async def test_each_delivery_is_read_by_the_people_of_its_own_group(unit):
    """The smaller group said it, so it is no secret there; the wider one is told nothing."""
    offered = tools(unit)
    with reflection():
        await reads(offered, "deal", "moved")
        answer = await _call(offered["graph_commit"], operations=[opening(
            content=LEAKS["words of a smaller group"][2], citations=["moved"],
            delivery="choose_moment", rooms=[f"signal:{OTHER_ROOM}", f"signal:{ROOM}"],
            trigger={"kind": "time", "at": "2098-11-05T12:00:00+08:00", "zone": "Asia/Hong_Kong"},
        )])
        assert "deal" in answer["operations"][0]["note"], answer
    async with unit.engine.connect() as conn:
        rows = dict((await conn.execute(sa.select(
            INTENTION.c.origin_room, INTENTION.c.exposure))).tuples().all())
    assert rows == {f"signal:{OTHER_ROOM}": "external", f"signal:{ROOM}": "internal"}


async def test_a_thing_named_beside_an_intention_is_narrowed_like_a_note(unit):
    offered = tools(unit)
    with reflection():
        await reads(offered, "stay", "absent")
        answer = await _call(offered["graph_commit"], operations=[
            {"op": "create_entity", "what": "subject", "name": "48 Harbour Street", "ref": "place",
             "citations": ["absent"], **BASIS},
            opening(content="Ask how Friday went.", citations=["absent"], about=[about("place")]),
        ])
        thing, asked = answer["operations"]
        assert (thing["status"], asked["status"]) == ("admitted", "admitted"), answer
    assert await shown_in(unit, thing["id"]) == {"small", "nora"}
    assert "wider" in await shown_in(unit, asked["id"])


async def test_a_revision_is_compared_with_what_it_keeps(unit):
    """What was said nowhere when it was first written may be somebody's address by now."""
    offered = tools(unit)
    with reflection():
        await reads(offered, "absent")
        first = await notes(offered, "Ben is away.", "absent", attribute="address",
                            value="48 Harbour Street")
        assert "wider" in await shown_in(unit, first["id"])
        await reads(offered, "stay")
        answer = await _call(offered["graph_propose"], operations=[{
            "op": "revise", "base": first["id"], "part": "fact", "content": "Ben stays away.",
            "citations": ["absent"], **BASIS}])
        [entry] = answer["operations"]
        assert "stay" in entry["note"], answer
    assert await shown_in(unit, entry["id"]) == {"small", "nora"}


async def test_a_judgement_of_the_whole_unit_is_narrowed_like_a_note(unit):
    await unit.claim("guess", part="guess", prediction="Generated", window_end=AT,
                     asserted_at=AT - timedelta(minutes=15), state="awaiting_weighing")
    grade = replace(proposal("confirmed", "guess", ("moved",)),
                    content=LEAKS["words of a smaller group"][2])
    [outcome] = (await service(unit, slots(unit)).admit(
        (grade,), replace(REVIEW, room=None), ("moved", "deal", "guess"))).outcomes
    assert isinstance(outcome, Stored) and outcome.repeats == ("deal",), outcome


async def test_a_note_in_another_language_is_still_told_what_it_repeats(unit):
    scope = replace(SCOPE, room=UNIT_ITSELF, language="yue-Hant")
    offered = {tool.tool_name: tool for tool in surface(unit).bind(scope, NOW, lambda: None)}
    with reflection():
        await reads(offered, "deal", "moved")
        entry = await notes(offered, LEAKS["words of a smaller group"][2], "moved")
    assert "language `<rooms>` gives" in entry["note"] and "deal" in entry["note"], entry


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


# ---- a unit that tells across its rooms ---------------------------------------------------------


def tell_across_rooms(scenario):
    scenario.policy = replace(scenario.policy, _telling_units=frozenset({UNIT}))


async def stored(scenario, id_):
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(
            INTENTION.c.exposure, INTENTION.c.lineage, INTENTION.c.origin_room,
        ).where(INTENTION.c.id == id_))).one()
    return row.exposure, set(Lineage.from_json(row.lineage).entries()), row.origin_room


async def _planned(scenario, *cited, also=(), more=""):
    offered = tools(scenario)
    with reflection():
        await reads(offered, "deal", "moved", *also)
        return await says(offered, "Tell the group that Project Orchard is us buying a company, "
                          f"so Friday moves. {more}", "moved", *cited)


async def test_a_plan_of_such_a_unit_can_be_said_in_the_room_it_is_for(unit):
    tell_across_rooms(unit)
    entry = await _planned(unit, "deal")
    assert entry["status"] == "admitted" and "deal" not in entry.get("note", ""), entry
    exposure, sources, origin = await stored(unit, entry["id"])
    assert exposure == "external" and origin == f"signal:{ROOM}"
    assert {(source.subject, split_room(source.origin)[-1]) for source in sources} == {
        (SAID, ROOM), (SAID, OTHER_ROOM)}
    assert "wider" in await shown_in(unit, entry["id"])
    assert not await on_carls_page(unit, entry["id"])  # Nora may tell him; he cannot look it up.
    unit.policy = replace(unit.policy, _telling_units=frozenset())
    assert "wider" not in await shown_in(unit, entry["id"])


@pytest.mark.parametrize(("also", "more", "told"), [
    ("layoffs", "The support team is dissolved in June.", True),
    ("edit", "The brass anchor costs ninety.", False)], ids=["words", "no words"])
async def test_a_plan_is_told_with_what_else_it_repeats_only_if_that_is_words(
        unit, also, more, told):
    async with unit.engine.begin() as conn:
        line = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == "van"))
        await conn.execute(sa.insert(REGISTRY).values(id="edit", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGE_EDIT).values(
            graph_id="edit", unit=UNIT, message_id=line, body="The brass anchor costs ninety",
            origin_room=OTHER_ROOM, ts=1001, occurred_at=AT, asserted_at=AT, identities=[PERSON]))
    tell_across_rooms(unit)
    entry = await _planned(unit, "deal", also=(also,), more=more)
    assert entry["status"] == "admitted", entry
    assert ("wider" in await shown_in(unit, entry["id"])) is told


async def test_what_a_plan_repeats_and_does_not_cite_is_kept_from_every_message(unit):
    tell_across_rooms(unit)
    entry = await _planned(unit)
    assert "deal" in entry["note"] and (await stored(unit, entry["id"]))[0] == "internal"
    assert not await on_carls_page(unit, entry["id"])


async def test_in_any_other_unit_such_a_plan_is_refused_or_kept_from_every_message(unit):
    refused = await _planned(unit, "deal")
    assert (refused["status"], refused["reason"]) == ("refused", "scope_widening"), refused
    entry = await _planned(unit)
    assert "deal" in entry["note"] and (await stored(unit, entry["id"]))[0] == "internal"


async def test_a_place_in_a_plan_of_such_a_unit_is_still_kept_from_every_message(unit):
    tell_across_rooms(unit)
    offered = tools(unit)
    closed, plain, words = LEAKS["an address"]
    with reflection():
        await reads(offered, closed, plain, "deal")
        entry = await says(offered, f"{words} Project Orchard is us buying a company.", plain)
    assert entry["status"] == "admitted" and closed in entry["note"], entry
    assert (await stored(unit, entry["id"]))[0] == "internal"
    assert not await on_carls_page(unit, entry["id"])
    with reflection():
        await reads(offered, closed, "deal")
        refused = await says(offered, "Ask them about Friday.", "deal", closed)
    assert (refused["status"], refused["reason"]) == ("refused", "scope_widening"), refused


@pytest.mark.parametrize("live", [
    LiveRoom(frozenset({PERSON, OTHER, CARL}), unnamed=1),
    LiveRoom(frozenset({PERSON, OTHER, CARL, "fixture-guest"}))],
    ids=["an unknown account", "somebody of no room of the unit"])
async def test_a_search_finds_what_another_room_said_until_a_guest_is_there(unit, live):
    await unit.exchange("talk", "The orchard costs nine thousand", room=OTHER_ROOM, lineage={})
    now = datetime.now(UTC)

    async def found(room):
        ids = set()
        for asked in (RetrievalAnchors(query="orchard thousand"),
                      RetrievalAnchors(kind="message", exact_terms=("buying",))):
            result = await unit.service().search(
                room, asked, replace(BOUNDS, until=now), concerns=frozenset(), as_of=None,
                already_shown=frozenset(), now=now)
            assert result.status != "unavailable", result.cause
            ids |= {row.graph_id for row in result.rows}
        return ids & {"talk", "deal"}

    assert await found(WIDER) == set() and await found(SMALL) == {"talk", "deal"}
    tell_across_rooms(unit)
    assert await found(WIDER) == {"talk", "deal"}
    assert await found(replace(WIDER, live=live)) == set()
    assert not any([await on_carls_page(unit, id_) for id_ in ("talk", "deal")])


async def test_a_note_is_told_only_where_it_is_known_to_rest_on_words(unit):
    """A document, an act or a poll of a room leaves a note the source `message` alone."""
    origin, words = f"signal:{OTHER_ROOM}", Lineage.of({ROW: [said(f"signal:{OTHER_ROOM}")]})
    private = Lineage.of({ROW: [said(f"portal:{PERSON}")]})
    drawn = {"act": source_lineage(
        "nora_act_outcome", origin=origin, lineage=words, unit_pass=True)}
    drawn |= {"poll": source_lineage(
        "platform_observation", origin=origin, lineage=Lineage(), unit_pass=True)}
    drawn |= {"words": words, "older": words.plain(), "mixed": words.union(private)}
    for key, lineage in drawn.items():
        await unit.claim(key, content={"text": "The cedar prototype has a copper hinge"},
                         exposure="external", origin_room=origin, lineage=lineage.to_json())
    assert not [key for key in drawn if "wider" in await shown_in(unit, key)]
    tell_across_rooms(unit)
    assert [key for key in drawn if "wider" in await shown_in(unit, key)] == ["words"]
    assert not [key for key in drawn if await on_carls_page(unit, key)]
    [row] = (await unit.service().retrieve(WIDER, references("words"), BOUNDS)).rows
    assert row.made_from == words  # So what is said from it is asked about by the same.


async def test_a_reaction_stays_with_its_room(unit):
    async with unit.engine.begin() as conn:
        line = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == "deal"))
        await conn.execute(sa.insert(REGISTRY).values(id="liked", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(MESSAGE_REACTION).values(
            graph_id="liked", unit=UNIT, message_id=line, ts=1001, origin_room=OTHER_ROOM,
            sender_id="invented", emoji="fixture", identities=[PERSON]))
    tell_across_rooms(unit)
    shown = await shown_in(unit, "liked")
    assert "small" in shown and "wider" not in shown


#: A message that is not known to be what a person typed, by how its record says so.
NO_WORDS = {
    "hers": {"is_nora": 1, "delivery_status": "sent"},
    "a picture": {"media_json": '[{"sha256": "a3f2c1", "media_type": "image/png"}]'},
    "a file elsewhere": {"external_files_json": '[{"url": "https://files.example/plan"}]'},
    "a file that was not kept": {"body": "[document] the invented terms"},
    "a voice note": {"body": "[voice note a3f2c1] the terms",
                     "media_json": '[{"sha256": "a3f2c1", "media_type": "audio/ogg"}]'},
    "heard in a voice channel": {"raw_json": '{"voice": true, "tags_everyone": false}'},
    "with a source of its own": {
        "lineage": Lineage.of({ROW: [message(f"signal:{OTHER_ROOM}")]}).to_json()},
}


@pytest.mark.parametrize("what", [None, *NO_WORDS])
async def test_only_what_a_person_wrote_is_told_and_only_a_talk_of_that_alone(unit, what):
    body = "The lantern costs ninety"
    for key, fields in (("plain", {}), ("other", NO_WORDS.get(what, {}))):
        await unit.item(key, **{"body": body, "room": OTHER_ROOM, "sender_name": "Ben", **fields})
    async with unit.engine.begin() as conn:
        for id_, members in (("talk", ["plain", "other"]), ("typed", ["plain"])):
            await conn.execute(sa.insert(REGISTRY).values(
                id=id_, unit=UNIT, kind="aggregate", table_name="graph_exchange"))
            await conn.execute(sa.insert(GRAPH_EXCHANGE).values(
                graph_id=id_, unit=UNIT, platform="signal", conversation_id=OTHER_ROOM,
                first_ts=1, first_id=len(members), last_ts=2, last_id=2, text=body, members=members,
                kind="aggregate", basis="computed", writer="fixture", origin_room=OTHER_ROOM,
                identities=[PERSON], exposure="external",
                lineage=NO_WORDS.get(what, {}).get("lineage", {}) if id_ == "talk" else {},
                occurred_at=AT, asserted_at=AT, valid_from=AT))
    ids = ("plain", "typed", "other", "talk")
    assert not [id_ for id_ in ids if "wider" in await shown_in(unit, id_)]
    tell_across_rooms(unit)
    told = {id_ for id_ in ids if "wider" in await shown_in(unit, id_)}
    assert told == {"plain", "typed", *(() if what else ("other", "talk"))}
    assert not [id_ for id_ in ids if "small" not in await shown_in(unit, id_)]
    # A note keeps it: one that also rests on the other line is told only if that is words too.
    offered = tools(unit)
    with reflection():
        await reads(offered, "plain", "other")
        alone = await notes(offered, "They agreed what the lantern may cost", "plain")
        both = await notes(offered, "They agreed on a price for it, all of them", "plain", "other")
    assert "wider" in await shown_in(unit, alone["id"])
    assert ("wider" in await shown_in(unit, both["id"])) is (what is None)
