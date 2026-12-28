"""Resolve pass anchors against a generated unit through the SQL scope."""

from dataclasses import replace
from datetime import timedelta

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import LiveRoom
from nora.memory.adapters.matters import MATTERS_SHOWN
from nora.memory.adapters.pass_anchors import SqlPassAnchors
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import (
    AnchorItem,
    CalledInput,
    PassScope,
    ProactiveInput,
    ReviewInput,
    WakeInput,
)
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.policy import Policy
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    Scenario,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario
from tests.infra.test_situation_staleness import intention, refuse_count, serves

scenario = scope_scenario
SCOPE = PassScope(READ, UNIT)
NOW = AT + timedelta(hours=1)


def reader(scenario: Scenario) -> SqlPassAnchors:
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return SqlPassAnchors(scenario.engine, access, LineagePolicy.from_policy(
        scenario.policy, access=access, circles=circles_from_persons(scenario.persons),
    ))


async def pointers(scenario: Scenario) -> None:
    for kind, ref, key in (
        ("identity", PERSON, "person-here"), ("identity", OTHER, "person-other"),
        ("room", ROOM, "room-here"), ("room", OTHER_ROOM, "room-other"),
        ("unit", UNIT, "unit-pointer"), ("nora", "nora", "nora-pointer"),
    ):
        await scenario.entity(key, pointer_kind=kind, pointer_ref=ref)


async def test_called_anchors_its_item_quote_subject_room_and_resolved_people(scenario) -> None:
    await pointers(scenario)
    await scenario.entity("stray-identity", pointer_kind="identity", pointer_ref="unresolved")
    data = CalledInput(
        AnchorItem("addressing", "Own question", (PERSON, "unresolved")), "quote", "asked-about")
    result = await reader(scenario).build(declaration("called"), data, SCOPE, NOW)
    assert result.cause is None
    assert result.anchors == RetrievalAnchors(
        ("addressing", "quote", "asked-about", "room-here", "person-here"),
        query="Own question",
    )
    assert [subject.pointer_ref for subject in result.people] == [PERSON]


async def test_proactive_anchors_intention_basis_parent_room_and_people(scenario) -> None:
    await pointers(scenario)
    scenario.policy = Policy(tuple(  # Who is here is in the room it is from too.
        replace(room, persons=frozenset({PERSON, OTHER})) for room in scenario.policy.rooms()))
    await intention(scenario, "due", identities=[OTHER], origin_room=OTHER_ROOM)
    await intention(scenario, "parent")
    await scenario.claim("basis")
    await write_edge(scenario, "due", "basis", "rests_on")
    await serves(scenario, "due", "parent")
    result = await reader(scenario).build(
        declaration("proactive"), ProactiveInput("due"), SCOPE, NOW,
    )
    assert result.anchors == RetrievalAnchors(
        ("due", "basis", "parent", "room-other", "person-other"),
    )


async def test_wake_anchors_claimed_stimuli_items_rooms_people_and_intentions(scenario) -> None:
    await pointers(scenario)
    await scenario.item("stimulus-item")
    await intention(scenario, "dependent")
    await intention(scenario, "touched")
    await write_edge(scenario, "touched", "stimulus-item", "cites")
    await scenario.claim("non-intention")
    data = WakeInput((
        GraphStimulus(UNIT, "new_item", "stimulus-item", AT, "fixture", ROOM, PERSON,
                      dependents=("dependent", "non-intention")),
        GraphStimulus(UNIT, "intention_due", "dependent", AT, "fixture", OTHER_ROOM, OTHER),
    ))
    result = await reader(scenario).build(declaration("wake"), data, SCOPE, NOW)
    assert [row.graph_id for row in result.anchors.came_in] == ["stimulus-item"]
    assert replace(result.anchors, came_in=()) == RetrievalAnchors((
        "stimulus-item", "dependent", "touched", "room-here", "room-other",
        "person-other", "person-here",
    ))


async def test_a_wake_is_told_of_no_matter_its_room_may_not_know(scenario) -> None:
    """Eighty that end sooner and are not for it take no place of one that is."""
    await scenario.item("stimulus-item", room=DM, dm=True, person=OTHER)
    plan = {"part": "situation", "sort": "plan"}
    for number in range(MATTERS_SHOWN + 1):
        await scenario.claim(f"theirs-{number}", **plan, valid_to=NOW + timedelta(days=1))
    for key, room in (("own", DM), ("shared", OTHER_ROOM)):
        await scenario.claim(key, **plan, origin_room=f"signal:{room}",
                             valid_to=NOW + timedelta(days=2))
    stimulus = GraphStimulus(UNIT, "new_item", "stimulus-item", AT, "fixture", DM, OTHER)
    private = PassScope(ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))), UNIT)
    told = {}
    for name, scope in (("private", private), ("group", SCOPE)):
        result = await reader(scenario).build(
            declaration("wake"), WakeInput((stimulus,)), scope, NOW)
        assert result.cause is None
        told[name] = {matter.id for matter in result.matters}
    assert told["private"] == {"own", "shared"}
    assert len(told["group"]) == MATTERS_SHOWN + 1 and not told["group"] & {"own", "shared"}


@pytest.mark.parametrize("lessons", [(), ("named-lesson",)])
async def test_review_anchors_past_guesses_and_explicit_lessons(
    scenario, lessons,
) -> None:
    await intention(scenario, "past-deadline", deadline=NOW)
    await intention(scenario, "past-review", review_time=AT)
    await intention(
        scenario, "past-drop", drop_when_form="deadline", drop_when={"at": AT.isoformat()},
    )
    later = NOW + timedelta(hours=1)
    await intention(scenario, "future", deadline=later, review_time=later,
                    drop_when_form="deadline", drop_when=later.isoformat())
    await scenario.claim("past-guess", part="guess", prediction="Generated", window_end=AT)
    await scenario.claim("future-guess", part="guess", prediction="Generated", window_end=later)
    await scenario.claim("named-lesson", part="lesson")
    await scenario.claim("unrequested-lesson", part="lesson")
    after, picked = None, []
    for _ in range(4):
        result = await reader(scenario).build(
            declaration("review"), ReviewInput(lessons, after=after), SCOPE, NOW,
        )
        assert result.anchors == RetrievalAnchors(result.review_due)
        after = result.review_next
        picked.append(result.review_due)
    turn = [(key,) for key in (*lessons, "past-guess")]
    assert picked == (turn * 4)[:4]


async def test_review_anchors_use_semantic_time_for_claim_expiry(scenario) -> None:
    wall_time = await scenario.now()
    now = wall_time - timedelta(days=2)
    await scenario.claim(
        "due-guess", part="guess", prediction="Generated", asserted_at=now - timedelta(days=1),
        window_end=now, valid_to=now + timedelta(days=1),
    )
    anchors = reader(scenario)
    data = ReviewInput(())
    historical = await anchors.build(declaration("review"), data, SCOPE, now)
    assert historical.review_due == ("due-guess",)
    production = await anchors.build(declaration("review"), data, SCOPE, wall_time)
    assert production.cause is None
    assert production.review_due == ()


async def test_a_failed_anchor_statement_returns_an_unavailable_cause(scenario) -> None:
    await pointers(scenario)
    data = CalledInput(AnchorItem("addressing", "Own question", (PERSON,)))
    anchors = reader(scenario)
    assert (await anchors.build(declaration("called"), data, SCOPE, NOW)).anchors.graph_ids
    with refuse_count(scenario.engine, "(entity.pointer_kind, entity.pointer_ref) IN"):
        result = await anchors.build(declaration("called"), data, SCOPE, NOW)
    assert result.cause == "anchor_read_failed"
    assert result.anchors == RetrievalAnchors()
