"""What the unit owns or reads as one: what was given to it, every room, never a direct one."""
from __future__ import annotations

from dataclasses import replace

from nora.domain.lineage import ROW, Lineage, LineageEntry, unresolved
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.policy import Conversation, Policy
from tests.infra.test_retrieval_scope import (
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    SPOKEN,
    UNIT,
    LiveRoom,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention


async def test_a_unit_owned_row_shows_across_its_unit(scenario) -> None:
    outside = Conversation("signal", frozenset({"outside"}), frozenset({PERSON}),
                           primary_id="outside", unit="affiliate")
    both = frozenset({PERSON, OTHER})  # Everybody of the unit heard what is said in `ROOM`.
    scenario.policy = Policy((*(
        replace(room, persons=both) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()), outside))
    visible = {"unit-claim", "unit-intention", "unit-entity"}
    await scenario.claim("unit-claim", origin_room=None, lineage=SPOKEN)
    await intention(scenario, "unit-intention", origin_room=None, lineage=SPOKEN)
    await scenario.entity("unit-entity", origin_room=None, basis="inferred",
                          reasoning="deduced", confidence="high", lineage=SPOKEN)
    await scenario.claim("unlabelled", origin_room=None)
    limited = {
        "unresolved-room": unresolved(f"signal:{ROOM}"),
        "unresolved-no-room": unresolved(None),
        "legacy-room": LineageEntry("legacy", None, f"signal:{ROOM}"),
        "legacy-no-room": LineageEntry("legacy", None, None),
    }
    for key, entry in limited.items():
        await scenario.claim(key, origin_room=None, lineage=Lineage.of({ROW: (entry,)}).to_json())
    anchors = references("unlabelled", *sorted(visible | limited.keys()))
    other = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))
    direct = ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER})))
    svc = scenario.service()
    for reading, expected in (
        (READ, visible | {"unresolved-room", "legacy-room"}),
        (other, visible),
        (direct, visible),
        (ReadingRoom("signal", "outside"), set()),
    ):
        result = await svc.retrieve(reading, anchors, BOUNDS)
        assert result.status != "unavailable"
        assert {row.graph_id for row in result.rows} == expected


async def test_a_wake_reads_every_room_of_its_unit(scenario):
    for key, room in (("first-room-message", ROOM), ("second-room-message", OTHER_ROOM)):
        await scenario.item(key, room=room)
    result = await scenario.service().retrieve(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True),
        RetrievalAnchors(graph_ids=("first-room-message", "second-room-message")), BOUNDS)
    assert {row.graph_id for row in result.rows} == {"first-room-message", "second-room-message"}


async def test_a_unit_read_never_opens_a_direct_room(scenario):
    await scenario.item("fixture-group")
    await scenario.item("fixture-foreign", unit="another-unit")
    await scenario.item("fixture-direct", room=DM, dm=True, person=OTHER)
    await scenario.item("fixture-unplaced", room="unplaced-fixture")
    await scenario.item("fixture-operator", exposure="operator")
    await scenario.exchange("fixture-direct-exchange", room=DM, dm=True, person=OTHER)
    await scenario.claim("fixture-removed", state="hidden")
    await scenario.inferred_claim("fixture-derived", "fixture-direct")
    await scenario.social("fixture-opted-out", OTHER)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))
    refs = "group direct direct-exchange unplaced operator removed derived foreign opted-out"
    result = await scenario.service().retrieve(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True),
        references(*(f"fixture-{ref}" for ref in refs.split())), BOUNDS)
    assert {row.graph_id for row in result.rows} == {"fixture-group"}
