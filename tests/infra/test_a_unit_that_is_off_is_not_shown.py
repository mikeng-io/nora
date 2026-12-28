"""What a unit that is off holds is on no page, not even for a person of both units whose permission
for its room still stands. The pages ask the real access what they may see, over stored rows."""



import pytest

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.resource_registry import room_address
from nora.people import AuthorityService
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.portal_access import named_viewable_rooms, viewer_scopes
from nora.policy import Conversation, Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_graph_holdings import NOW, _iso, ago, claim, intention, make_door
from tests.infra.test_graph_threads import A, B, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_retrieval_scope import ROOM, UNIT
from tests.web.test_management_reads_api import _publish

LEFT, LEFT_ROOM = "unit-that-is-off", "room-that-is-off"


def _named(*rooms):
    held = tuple(Conversation("signal", frozenset({room}), frozenset({A, B}), primary_id=room,
                              unit=unit) for room, unit in rooms)
    return Policy(held, _by_id={("signal", room.primary_id): room for room in held})


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
async def test_a_person_of_both_units_finds_what_one_holds_only_while_it_is_on(
    scenario, aiohttp_client, on,
):
    both = _named((ROOM, UNIT), (LEFT_ROOM, LEFT))
    scenario.policy = both
    # A room is known as a group by what was said in it.
    await scenario.item(f"line:{LEFT_ROOM}", unit=LEFT, room=LEFT_ROOM, person=A)
    for unit, room, key in ((UNIT, ROOM, "here"), (LEFT, LEFT_ROOM, "left")):
        await claim(scenario, f"claim:{key}", unit=unit, origin_room=f"signal:{room}",
                    at=ago(hours=2))
        await intention(scenario, f"intention:{key}", unit=unit, room=room, at=ago(hours=3))
    if not on:
        scenario.policy = _named((ROOM, UNIT))
    door = await make_door(scenario, aiohttp_client)
    statements, grants = FakeStatementRecord(), FakeGrantStore()
    asked = AuthorityService(door.graph.bindings, statements, grants,
                             FileTopologySource(both))
    for room in (ROOM, LEFT_ROOM):
        await _publish(statements, asked, Statement(
            Identity(A), Action.VIEW, room_address("signal", room), Effect.ALLOW, authored()))
    topology = FileTopologySource(scenario.policy)
    authority = AuthorityService(door.graph.bindings, statements, grants, topology)
    door.graph.scopes[A] = seen = await viewer_scopes(A, topology=topology, authority=authority)

    assert (LEFT in seen.units, ("signal", LEFT_ROOM) in seen.rooms) == (on, on)
    named = await named_viewable_rooms(A, topology=topology, authority=authority)
    assert (("signal", ROOM) in named, ("signal", LEFT_ROOM) in named) == (True, on)

    async def shown(unit):
        _, body = await door.get(unit=unit, until=_iso(NOW))
        page = (body.get("payload") or {}).get("items") or []
        threads = await _reads(door.graph).list_threads(A, unit=unit, limit=9, cursor=None)
        listed = threads.payload.items if threads.payload else ()
        return {item["id"] for item in page}, len(listed)

    assert await shown(UNIT) == ({"claim:here", "intention:here"}, 1)
    assert await shown(LEFT) == (({"claim:left", "intention:left"}, 1) if on else (set(), 0))
    for key in ("claim:here", "intention:here", "claim:left", "intention:left"):
        status, body = await door.get(f"/{key}")
        assert bool(status == 200 and body.get("payload")) is (on or key.endswith("here")), key
