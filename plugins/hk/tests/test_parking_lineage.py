"""`parking_search`'s implicit position is the asker's live, managed circle, re-read after every
provider await; a named public place needs no circle. Driven against core's managed presence
world (`tests.integration.test_managed_presence`)."""

from __future__ import annotations

from dataclasses import replace

from nora_hk.plugin import PLUGIN
from nora_hk.sources import HkSources
from nora_hk.testing import CannedNearbyParking

from nora.agent.room import Room
from nora.testing import FakeRosterSource
from nora.testing.eval_backends import CannedRouteSource
from tests.integration.test_managed_presence import PERSON
from tests.integration.test_managed_presence import case as case
from tests.integration.test_managed_presence import location as location


def _tools(deps, route, *, nearby=None):
    sources = HkSources(nearby=nearby if nearby is not None else CannedNearbyParking())
    specs = PLUGIN.tool_specs(
        replace(
            deps,
            collaborators=replace(
                deps.collaborators,
                location=replace(deps.collaborators.location, route_source=route),
            ),
        ),
        sources,
    )
    return {spec.name: spec.call for spec in specs}


async def test_implicit_parking_reads_current_circle_but_explicit_public_place_is_independent(
    case, location,
):
    tools = _tools(location.deps, CannedRouteSource())
    assert (await tools["parking_search"]())["status"] == "ok"
    await case.bindings.revoke_binding(account=case.ident)
    assert (await tools["parking_search"]())["status"] == "unavailable"
    await location.server.close()
    assert (await tools["parking_search"]("Generated Public Plaza"))["status"] == "ok"


async def test_implicit_parking_rechecks_after_provider_await(case, location):
    class HoldAfterSearch(CannedNearbyParking):
        async def nearby_parking(self, **kwargs):
            rows = await super().nearby_parking(**kwargs)
            await case.bindings.hold_identity(
                person_id=PERSON, operation_id="generated-search-hold")
            return rows

    tools = _tools(location.deps, CannedRouteSource(), nearby=HoldAfterSearch())
    result = await tools["parking_search"]()
    assert result["status"] == "unavailable" and "parking" not in result
    await case.bindings.release_identity_hold(person_id=PERSON,
                                             operation_id="generated-search-hold")
    positive = _tools(location.deps, CannedRouteSource())
    assert (await positive["parking_search"]())["status"] == "ok"


async def test_implicit_parking_uses_a_position_only_where_it_may_be_told(case, location):
    """The switch of the room decides it, and an unknown account there changes nothing."""
    here = location.deps.room
    crowd = Room(platform="signal", conversation_id="generated-location-room",
                 access=location.access, roster_source=FakeRosterSource(groups={
                     "generated-location-room": (
                         frozenset({"+85290000140"}), frozenset({"generated-unknown"}))}))
    unread = Room(platform="signal", conversation_id="generated-location-room",
                  access=location.access, roster_source=FakeRosterSource(fail=True))
    lineage = location.deps.lineage
    rooms = tuple(replace(facts, location=False) for facts in lineage.rooms)
    off = replace(lineage, rooms=rooms, _by_id={})
    for room, asked, status, words in (
        (here, lineage, "ok", ""), (crowd, lineage, "ok", ""),
        (here, off, "unavailable", "can't use anyone's position"),
        (unread, lineage, "unavailable", "can't confirm who's here"),
    ):
        tools = _tools(
            replace(
                location.deps,
                turn=replace(location.deps.turn, room=room),
                collaborators=replace(
                    location.deps.collaborators,
                    memory=replace(location.deps.collaborators.memory, lineage=asked),
                ),
            ),
            CannedRouteSource(),
        )
        told = await tools["parking_search"]()
        assert told["status"] == status and words in told["note"], told
