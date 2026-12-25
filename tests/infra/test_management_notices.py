"""Who is told of a change in `management`, over Postgres and the real rules of access: whoever
sees the person or may view the room, and whoever may read such a statement there."""

from __future__ import annotations

import functools
from typing import Any
from uuid import uuid4

import sqlalchemy as sa

from nora.app.api import live_changes
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import ContractName
from nora.domain.changes import (
    CHANGES_CHANNEL,
    Change,
    ChangeFeed,
    decode_change,
    management_notice,
)
from nora.domain.identity import room_handle
from nora.domain.managed import CheckResult, OutcomeStatus, PersonLifecycle
from nora.domain.resource_registry import Conversation, room_address
from nora.domain.rollup import room_key
from nora.infra.sql.engine import connect_listener, listen_dsn
from nora.infra.sql.schema_managed import MANAGED_PERSON
from nora.people import (
    AuthorityService,
    ManagedChangeAudience,
    OwnChangeAudience,
    PeopleChangeAudience,
    PeopleInReach,
    viewer_scopes,
)
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.domain.people_in_reach import Look
from nora.policy import Policy
from tests.infra.test_people_in_reach import (
    CHESS,
    FLAT,
    HIKERS,
    HIKERS_MOVED,
    PLAZA,
    VIEWER,
    World,
    _caller,
    _room,
    _view,
    world,
)

__all__ = ["world"]


def _look(person_id: str) -> Change:
    return management_notice("identities", person=person_id)


async def test_a_new_look_is_told_with_its_write_and_a_repeat_tells_nothing(
    world: World, clean_pg_url: str,
) -> None:
    heard: list[Change | None] = []
    conn = await connect_listener(listen_dsn(clean_pg_url), "generated-listener")
    try:
        await conn.add_listener(
            CHANGES_CHANNEL, lambda _c, _pid, _ch, payload: heard.append(decode_change(payload)))
        op = uuid4()
        for _ in range(2):
            await world.looks.submit(_caller(), operation_id=op, look=Look(hue=5))
        # Postgres delivers in commit order, so this one comes after any the repeat had sent.
        await world.looks.submit(_caller("person-ada"), operation_id=uuid4(), look=Look(hue=6))
        await conn.execute("SELECT 1")
    finally:
        await conn.close()
    assert heard == [_look(VIEWER), _look("person-ada")]


async def test_only_those_who_see_somebody_are_told_and_losing_sight_is_a_loss(
    world: World,
) -> None:
    audience = PeopleChangeAudience(world.reach)

    async def view() -> Any:
        found = await audience.reach(VIEWER)
        assert found is not None
        return found

    before = await view()
    assert before.sees(_look("person-ada")) and before.sees(_look(VIEWER))
    assert not before.sees(_look("person-far"))
    assert not before.lost_since(await view()) and not before.gained_since(await view())

    # Still seen in the flat, so only the list of the hikers' room is shorter.
    await world.bindings.set_membership(
        person_id="person-ben", scope=_room(HIKERS_MOVED), member=False, source="generated-list")
    shorter = await view()
    assert shorter.lost_since(before) and not shorter.gained_since(before)
    assert before.gained_since(shorter)

    await world.bindings.set_lifecycle(
        person_id="person-ada", lifecycle=PersonLifecycle.SUSPENDED)
    gone = await view()
    assert gone.lost_since(shorter) and not gone.sees(_look("person-ada"))

    world.grants.down = True
    assert await audience.reach(VIEWER) is None


async def test_a_room_lost_is_a_loss_even_where_nobody_was_named(world: World) -> None:
    audience = PeopleChangeAudience(world.reach)
    before = await audience.reach(VIEWER)
    await world.access(release=[_view(ANYONE, PLAZA)])
    after = await audience.reach(VIEWER)
    assert before is not None and after is not None and after.lost_since(before)


async def test_a_new_name_is_told_to_whoever_sees_the_person_or_may_view_the_room(
    world: World,
) -> None:
    audience = PeopleChangeAudience(world.reach)

    async def told(change: Any) -> tuple[bool, bool]:
        """Whether the viewer lost something, and whether something is there or reads anew."""
        before = await audience.reach(VIEWER)
        await change()
        after = await audience.reach(VIEWER)
        assert before is not None and after is not None
        return after.lost_since(before), after.gained_since(before)

    async def name_room(room: str) -> None:
        world.labels[room] = "A new name"

    async def name_person(person_id: str) -> None:
        async with world.engine.begin() as conn:
            await conn.execute(sa.update(MANAGED_PERSON).values(display_name="Renamed").where(
                MANAGED_PERSON.c.person_id == person_id))

    assert await told(lambda: name_room(FLAT)) == (False, True)
    assert await told(lambda: name_room(PLAZA)) == (False, True)  # viewed, its people not named
    assert await told(lambda: name_room(CHESS)) == (False, False)
    assert await told(lambda: name_person("person-ada")) == (False, True)
    assert await told(lambda: name_person("person-far")) == (False, False)

    view = await audience.reach(VIEWER)
    assert view is not None
    seen, unseen = (management_notice("rooms", room=room_handle(room_key("signal", room)))
                    for room in (PLAZA, CHESS))
    assert view.sees(seen) and not view.sees(unseen)


async def test_a_statement_is_told_of_to_whoever_may_read_it_there_and_to_nobody_else(
    world: World,
) -> None:
    topology = FileTopologySource(Policy(conversations=tuple(
        Conversation(platform="signal", ids=frozenset({room}), persons=None, unit="near")
        for room in (HIKERS, FLAT))))
    authority = AuthorityService(world.bindings, world.statements, world.grants, topology)
    audience = ManagedChangeAudience(topology=topology, authority=authority)

    async def change(**kinds: Any) -> None:
        out = await world.statements.change(operation_id=uuid4().hex, **kinds)
        assert out.status is OutcomeStatus.COMPLETE
        assert (await authority.publish()).status is OutcomeStatus.COMPLETE

    def manages(action: Action) -> Statement:
        return Statement(Identity(VIEWER), action, room_address("signal", FLAT), Effect.ALLOW,
                         authored())

    def stated(where: ResourceAddress, *actions: Action) -> Change:
        return management_notice("changes", "people", "statements", "subjects", resource=where,
                                 actions=actions)

    await change(release=[_view(Identity("person-far"), CHESS), _view(ANYONE, PLAZA)])
    await change(add=[manages(Action.MANAGE_GRANTS)])
    flat, hikers = (room_address("signal", room) for room in (FLAT, HIKERS))
    direct = ResourceAddress(ResourceKind.DIRECT_ROOM, VIEWER)

    before = await audience.reach(VIEWER)
    other = await audience.reach("person-ada")
    assert before is not None and other is not None
    assert before.sees(stated(flat, Action.VIEW)) and not other.sees(stated(flat, Action.VIEW))
    # Who may hand access on is read by whoever may do so too, and never merely by a manager.
    assert not before.sees(stated(flat, Action.DELEGATE))
    assert before.sees(stated(flat, Action.DELEGATE, Action.VIEW))
    assert before.sees(management_notice("resources", resource=flat))
    forged = Change(ContractName.MANAGEMENT, ("statements",), (flat.kind.value, flat.key))
    assert not before.sees(forged)
    for place in (hikers, direct, room_address("signal", "conv-gone")):  # managed by nobody here
        assert not before.sees(stated(place, *Action))
        assert not before.sees(management_notice("resources", resource=place))

    await change(add=[manages(Action.DELEGATE)])
    wider = await audience.reach(VIEWER)
    assert wider is not None and wider.gained_since(before) and not wider.lost_since(before)
    await change(release=[manages(Action.MANAGE_GRANTS), manages(Action.DELEGATE)])
    after = await audience.reach(VIEWER)
    assert after is not None and after.lost_since(before)
    assert not after.sees(stated(flat, Action.VIEW))
    world.grants.down = True
    assert await audience.reach(VIEWER) is None


async def test_the_doors_stream_asks_access_once_for_every_part_of_a_check(
    world: World, clean_pg_url: str,
) -> None:
    topology = FileTopologySource(Policy(conversations=tuple(
        Conversation(platform="signal", ids=frozenset({room}), persons=None, unit="near")
        for room in (HIKERS, FLAT))))
    authority = AuthorityService(world.bindings, world.statements, world.grants, topology)
    access = functools.partial(viewer_scopes, topology=topology, authority=authority)
    reach = PeopleInReach(topology=topology, authority=authority, reads=world.reads,
                          room_label=lambda _platform, _room: "")
    route = live_changes(
        database_url=clean_pg_url, topology=topology, authority=authority, people={
            ChangeFeed.PEOPLE: PeopleChangeAudience(reach),
            ChangeFeed.OWN: OwnChangeAudience(),
            ChangeFeed.MANAGED: ManagedChangeAudience(topology=topology, authority=authority)})
    route.hub.listening(True)
    caller = _caller()
    world.grants.asked = 0

    stream = await route.hub.open(caller, lambda: caller)

    assert stream is not None and stream._baseline.keys() == route.hub.audiences.keys()
    assert world.grants.asked == 1
    assert not isinstance(await access(VIEWER), CheckResult)
    assert world.grants.asked == 2  # the block ended with the check
    await route.hub.shutdown()
