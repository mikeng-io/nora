"""Adding by an id, and the sign from inside: until somebody shows that she is wanted there, a room
or a server is only written down (`docs/design/identity/resources.md`, Added and discovered)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nora.domain.access_contract import Action
from nora.domain.managed import PersonLifecycle, Verdict
from nora.domain.resource_registry import room_address, space_address
from nora.people.app.management_reach import resource_id
from nora.people.app.registry_inside import SaidInside
from nora.people.domain.member_lists import MemberList
from tests.infra.registry_desk import (
    CLUBS,
    FRIENDS,
    HOME,
    LABS,
    NEW_GROUP,
    allow,
    inside,
    open_desk,
    row_on,
    said,
)
from tests.unit.registry_shape import BOTS, CLUB

DONE = ("complete", None)
ASKED = ("rejected", "unconfirmed")
NEW_ROOM = room_address("whatsapp", NEW_GROUP)
SERVER = "100000000000000300"


@pytest.fixture
async def desk(clean_pg_url, tmp_path, aiohttp_client):
    async with open_desk(clean_pg_url, tmp_path, aiohttp_client) as held:
        yield held


async def test_a_room_added_by_its_id_waits_until_somebody_says_it_inside(desk):
    first = await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP,
                           unit=CLUBS)
    assert said(first) == ASKED and first["payload"]["effects"]["new_people"] is None
    added = await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP,
                           unit=CLUBS, confirmed=True)
    assert said(added) == DONE
    room = added["payload"]["subject"]
    shown = await desk.shown("clubber", room)
    assert shown["waiting"]["by"] == {"id": "clubber", "name": "Clubber"}
    assert shown["waiting"]["member_list"] and "settings" not in shown
    assert shown["parent"] == resource_id(CLUBS) and shown["actions"] == ["manage_rooms"]
    # Until then it is not registered, for anybody who asks.
    assert desk.policy.conversation("whatsapp", NEW_GROUP) is None
    assert await desk.shown("granter", room) is None
    assert said(await desk.ask("clubber", "change_resource", subject=NEW_ROOM, set={
        "proactive": True})) == ("rejected", "waiting")

    told = SaidInside("whatsapp", NEW_GROUP, "Late crew", closed=True)
    # Whoever may not manage rooms there is told what a room gets that nobody added.
    assert (await inside(desk, "granter", told)).reason == "no_such_unit"
    asked = await inside(desk, "clubber", told)
    assert asked.reason == "unconfirmed" and asked.effects.new_people is None
    assert (await inside(desk, "clubber", told, yes=True)).outcome.value == "complete"
    held = desk.policy.conversation("whatsapp", NEW_GROUP)
    assert (held.label, held.unit, held.ambient, held.tools) == (
        "Late crew", "club", False, frozenset())
    # Whoever registered it may not manage grants, so nobody was let in with it.
    assert await desk.may(None, Action.SPEAK, NEW_ROOM) is Verdict.DENIED
    assert "waiting" not in await desk.shown("clubber", room)


async def test_a_room_nobody_added_is_registered_by_the_words_said_in_it(desk):
    told = SaidInside("whatsapp", NEW_GROUP, "Match day", resource_id(CLUBS), closed=True)
    assert (await inside(desk, "top", replace(told, unit=None))).reason == "no_such_unit"
    assert (await inside(desk, "top", told, yes=True)).outcome.value == "complete"
    held = desk.policy.conversation("whatsapp", NEW_GROUP)
    # Another room of the unit has that name, which keeps this one out no more than none would.
    assert held.label.startswith("Match day (") and held.unit == "club"
    assert await desk.may(None, Action.SPEAK, NEW_ROOM) is Verdict.ALLOWED
    assert await desk.may(None, Action.VIEW, NEW_ROOM) is Verdict.DENIED


async def test_a_member_list_that_shows_whoever_added_it_is_a_sign(desk):
    await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP, unit=CLUBS,
                   name="Late crew", confirmed=True)
    key = "whatsapp", NEW_GROUP
    assert await desk.services.signs_from_inside.reconcile() == ()
    desk.lists.held[key] = MemberList(frozenset({"ada"}))
    assert await desk.services.signs_from_inside.reconcile() == ()
    assert desk.policy.conversation(*key) is None
    desk.lists.held[key] = MemberList(frozenset({"ada", "clubber"}))
    assert len(await desk.services.signs_from_inside.reconcile()) == 1
    assert desk.policy.conversation(*key).label == "Late crew"


@pytest.mark.parametrize("lost", ["the action", "the account"])
async def test_a_sign_counts_only_while_whoever_added_it_may_still_add_it(desk, lost):
    await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP, unit=CLUBS,
                   confirmed=True)
    held = allow("clubber", Action.MANAGE_ROOMS, CLUBS)
    if lost == "the action":
        await desk.services.statements.change(release=[held], operation_id="taken-back")
        await desk.services.authority.publish()
    else:
        await desk.services.bindings.set_lifecycle(
            person_id="clubber", lifecycle=PersonLifecycle.SUSPENDED)
    desk.lists.held["whatsapp", NEW_GROUP] = MemberList(frozenset({"clubber"}))
    assert await desk.services.signs_from_inside.reconcile() == ()
    assert (await row_on(desk, NEW_ROOM)).state == "waiting"
    if lost == "the action":
        await desk.give(held)
    else:
        await desk.services.bindings.set_lifecycle(
            person_id="clubber", lifecycle=PersonLifecycle.ACTIVE)
    assert len(await desk.services.reconcile()) == 1
    assert desk.policy.conversation("whatsapp", NEW_GROUP) is not None


async def test_a_server_is_confirmed_only_for_whoever_may_add_servers(desk):
    await desk.ask("top", "add_space", platform="discord", native_id=SERVER, unit=CLUBS,
                   confirmed=True)
    desk.lists.held["discord", SERVER] = MemberList(frozenset({"top"}))
    held = allow("top", Action.MANAGE_ROOMS, HOME)
    await desk.services.statements.change(
        release=[held], add=[replace(held, resource=CLUBS)], operation_id="only-the-group")
    await desk.services.authority.publish()
    assert await desk.services.signs_from_inside.reconcile() == ()
    assert (await row_on(desk, space_address("discord", SERVER))).state == "waiting"
    await desk.give(held)
    assert len(await desk.services.signs_from_inside.reconcile()) == 1


async def test_a_room_that_waits_for_another_group_is_registered_to_neither(desk):
    await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP, unit=CLUBS,
                   confirmed=True)
    await desk.give(allow("bo", Action.MANAGE_ROOMS, LABS))
    told = SaidInside("whatsapp", NEW_GROUP, "Late crew", resource_id(LABS), closed=True)
    for person, unit, reason in (("bo", LABS, "no_such_place"), ("bo", CLUBS, "no_such_unit"),
                                 ("top", LABS, "other_unit"), ("bo", None, "no_such_unit")):
        named = replace(told, unit=None if unit is None else resource_id(unit))
        assert (await inside(desk, person, named, yes=True)).reason == reason
        if person == "bo" and unit != LABS:  # as for one that nobody added
            unknown = replace(named, native_id="120360000000000078@g.us")
            assert (await inside(desk, person, unknown, yes=True)).reason == reason
    assert (await row_on(desk, NEW_ROOM)).state == "waiting"
    # Whoever manages rooms on the instance can have it wait there, and then it is that group's.
    assert said(await desk.ask(
        "top", "move_resource", subject=NEW_ROOM, unit=LABS, confirmed=True)) == DONE
    assert desk.policy.conversation("whatsapp", NEW_GROUP) is None
    assert (await inside(desk, "bo", told, yes=True)).outcome.value == "complete"
    assert desk.policy.conversation("whatsapp", NEW_GROUP).unit == "lab-9"


async def test_a_group_that_a_link_opens_is_asked_about_with_nobody_new(desk):
    lists = desk.lists.held
    lists["whatsapp", "120360000000000001@g.us"] = MemberList(frozenset({"cy"}))
    lists["telegram", "-1001000000002"] = lists["discord", CLUB] = MemberList(frozenset())
    lists["whatsapp", NEW_GROUP] = MemberList(frozenset({"cy"}))
    told = SaidInside("whatsapp", NEW_GROUP, "Late crew", resource_id(CLUBS))
    asked = await inside(desk, "clubber", told)
    assert (asked.reason, asked.effects.new_people, asked.effects.others_can_join) == (
        "unconfirmed", 0, True)
    assert (await inside(desk, "clubber", replace(told, closed=True))).outcome.value == "complete"


async def test_how_many_are_new_to_the_unit_is_told_first(desk):
    lists = desk.lists.held
    lists["whatsapp", "120360000000000001@g.us"] = MemberList(frozenset({"cy"}))
    lists["telegram", "-1001000000002"] = MemberList(frozenset({"di"}), (frozenset({"77"}),))
    lists["discord", CLUB] = MemberList(frozenset({"ada", "bo"}))
    lists["whatsapp", NEW_GROUP] = MemberList(
        frozenset({"cy", "desker"}), (frozenset({"+15550100"}), frozenset({"77"})))
    answer = await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP,
                            unit=CLUBS)
    assert said(answer) == ASKED and answer["payload"]["effects"]["new_people"] == 2
    lists["whatsapp", NEW_GROUP] = MemberList(frozenset({"cy", "ada"}))
    known = await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP,
                           unit=CLUBS)
    # Nobody is new, and from outside nobody can tell whether a link lets others in.
    assert known["payload"]["effects"]["new_people"] == 0 and said(known) == ASKED
    assert known["payload"]["effects"]["others_can_join"] is None


async def test_an_added_server_waits_and_takes_only_the_channels_it_is_given(desk):
    server, channel = space_address("discord", SERVER), "100000000000000301"
    assert said(await desk.ask("top", "add_space", platform="discord", native_id=SERVER,
                               unit=LABS, name="New one", confirmed=True)) == DONE
    assert (await desk.shown("top", server))["server"]["takes_new_channels"] is False
    given = {"platform": "discord", "native_id": f"{SERVER}/{channel}", "unit": LABS}
    assert said(await desk.ask("top", "add_room", **given)) == ("rejected", "no_such_place")
    desk.lists.held["discord", SERVER] = MemberList(frozenset({"top"}))
    assert len(await desk.services.signs_from_inside.reconcile()) == 1
    # Nora is in the server, so a channel of it waits for no other sign.
    lobby = await desk.ask("top", "add_room", **given, name="Lobby")
    assert said(lobby) == ASKED and lobby["payload"]["effects"]["new_people"] is None
    assert said(await desk.ask("top", "add_room", **given, name="Lobby", confirmed=True)) == DONE
    assert desk.policy.conversation("discord", f"{SERVER}/{channel}").label == "Lobby"


@pytest.mark.parametrize(("person", "told", "reason"), [
    ("clubber", {"platform": "whatsapp", "native_id": "15550107001@s.whatsapp.net"},
     "no_such_place"),
    ("clubber", {"platform": "telegram", "native_id": "7001"}, "no_such_place"),
    ("clubber", {"platform": "whatsapp", "native_id": NEW_GROUP, "unit": FRIENDS}, "no_such_unit"),
    ("clubber", {"platform": "whatsapp", "native_id": "120360000000000001@g.us"},
     "already_registered"),
    ("clubber", {"platform": "discord", "native_id": f"{CLUB}/{BOTS}"}, "already_registered"),
    # Rooms of other groups: nothing says that she is in them.
    ("clubber", {"platform": "telegram", "native_id": "-1001000000001"}, "no_such_place"),
    ("clubber", {"platform": "telegram", "native_id": "-4000001"}, "no_such_place"),
    ("top", {"platform": "telegram", "native_id": "-4000001"}, "already_registered"),
])
async def test_an_id_that_cannot_be_added_is_refused_and_tells_of_no_other_room(
    desk, person, told, reason,
):
    assert said(await desk.ask(person, "add_room", **{"unit": CLUBS, "confirmed": True, **told})
                ) == ("rejected", reason)
