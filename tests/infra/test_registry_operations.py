"""Groups, servers and rooms changed over the door: whoever may manage them does, sees that alone,
and is told of what changed meanwhile, and no change lets anybody in to more or loses a denial."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    ResourceAddress,
    Statement,
    derived_from,
)
from nora.domain.authentication import RoomAuthentication, SessionProof
from nora.domain.managed import Verdict
from nora.domain.resource_registry import room_address, space_address
from nora.people.app.management_reach import resource_id
from nora.people.app.registry_operations import SaidInside
from nora.people.app.registry_stage import revision_of
from nora.people.domain.member_lists import MemberList
from tests.infra.registry_desk import (
    BOARD,
    CLUB_SERVER,
    CLUBS,
    DESK_ROOM,
    FRIENDS,
    HOME,
    KITCHEN,
    LAB_SERVER,
    LABS,
    MATCH,
    NEW_GROUP,
    OPERATIONS,
    TOPIC,
    TRAVEL,
    VOICE_ROOM,
    Desk,
    allow,
    open_desk,
    said,
)
from tests.unit.registry_shape import BOTS, CLUB, DESK, LAB

DONE = ("complete", None)
ASKED = ("rejected", "unconfirmed")
NEW_ROOM = room_address("whatsapp", NEW_GROUP)
SERVER = "100000000000000300"


@pytest.fixture
async def desk(clean_pg_url, tmp_path, aiohttp_client):
    async with open_desk(clean_pg_url, tmp_path, aiohttp_client) as held:
        yield held


async def _row(desk: Desk, place: ResourceAddress) -> Any:
    rows = await desk.record.read()
    every: tuple[Any, ...] = (*rows.units, *rows.spaces, *rows.rooms)
    return next(row for row in every if row.key == place.key)


# --- groups ---------------------------------------------------------------


async def test_a_group_is_added_named_and_taken_away_once_it_is_empty(desk):
    made = await desk.ask("top", "add_unit", name="  Sunday hikers ")
    assert said(made) == DONE
    unit = made["payload"]["subject"]
    shown = await desk.shown("top", unit)
    assert (shown["label"], shown["primary"], shown["kind"]) == ("Sunday hikers", False, "unit")
    key = next(row.key for row in (await desk.record.read()).units if row.name == "Sunday hikers")
    assert "hikers" not in key

    named = await desk.ask("top", "change_resource", subject=unit, revision=shown["revision"],
                           set={"name": "Walkers"})
    assert said(named) == DONE and named["payload"]["effects"] is None
    assert (await desk.shown("top", unit))["label"] == "Walkers"
    removed = await desk.ask("top", "remove_resource", subject=unit,
                             revision=named["payload"]["revision"])
    assert said(removed) == DONE
    assert desk.policy.unit_name(key) != "Walkers"
    gone = await desk.shown("top", unit)
    assert (gone["removed"], gone["retired"], gone["name"]) == (True, True, "Walkers")
    back = await desk.ask("top", "restore_resource", subject=unit, revision=gone["revision"])
    assert said(back) == DONE and not (await desk.shown("top", unit))["retired"]


async def test_the_primary_group_and_one_with_rooms_stay(desk):
    for unit, reason in ((FRIENDS, "primary"), (CLUBS, "not_empty")):
        assert said(await desk.ask(
            "top", "remove_resource", subject=unit, confirmed=True)) == ("rejected", reason)


async def test_only_the_instance_makes_and_removes_groups_and_adds_servers(desk):
    for told in (
        {"kind": "add_unit", "name": "Mine"},
        {"kind": "remove_resource", "subject": CLUBS, "confirmed": True},
        {"kind": "add_space", "platform": "discord", "native_id": SERVER, "unit": CLUBS},
        {"kind": "move_resource", "subject": MATCH, "unit": CLUBS},
        {"kind": "change_resource", "subject": MATCH, "set": {"tools": ["weather"]}},
        {"kind": "change_resource", "subject": MATCH, "set": {"location_disclosure": True}},
    ):
        kind = told.pop("kind")
        assert said(await desk.ask("clubber", kind, **told)) == ("denied", "not_allowed"), kind
    assert said(await desk.ask(
        "clubber", "change_resource", subject=CLUBS, set={"name": "Ours"})) == DONE


# --- how a room and a server are set --------------------------------------


async def test_a_room_is_set_and_reads_back_as_it_was_set(desk):
    answer = await desk.ask("top", "change_resource", subject=DESK_ROOM, set={
        "name": "Front desk", "purpose": "Ask here", "ambient": True,
        "location_disclosure": False, "tools": ["trains"], "home_room": True, "proactive": False})
    assert said(answer) == DONE
    shown = await desk.shown("clubber", DESK_ROOM)
    assert shown["label"] == "Front desk" and shown["revision"] == answer["payload"]["revision"]
    assert shown["settings"] == {
        "purpose": "Ask here", "ambient": True, "tools": ["trains"], "location_disclosure": False,
        "home_room": True, "proactive": False, "voice": False}
    assert sorted(shown["own"]) == ["ambient", "location_disclosure", "tools"]
    # There is one home of a group, and Nora goes by it at once.
    assert not (await desk.shown("clubber", BOARD))["settings"]["home_room"]
    assert desk.policy.home_rooms()["club"].label == "Front desk"

    back = await desk.ask("top", "change_resource", subject=DESK_ROOM, set={
        "ambient": None, "location_disclosure": None, "tools": None, "purpose": None})
    assert said(back) == DONE
    shown = await desk.shown("clubber", DESK_ROOM)
    assert shown["own"] == [] and "purpose" not in shown["settings"]
    assert shown["settings"]["location_disclosure"] and shown["settings"]["tools"] == ["weather"]


async def test_the_voice_of_a_server_moves_to_one_other_room_of_it(desk):
    assert said(await desk.ask(
        "clubber", "change_resource", subject=DESK_ROOM, set={"voice": True})) == DONE
    assert desk.policy.voice_room("discord", CLUB).label == "Help desk"
    assert not (await desk.shown("clubber", VOICE_ROOM))["settings"]["voice"]
    assert said(await desk.ask("clubber", "change_resource", subject=MATCH, set={
        "voice": True})) == ("rejected", "not_a_setting")


async def test_what_a_room_has_of_its_own_it_keeps_whatever_its_server_gets(desk):
    await desk.ask("top", "change_resource", subject=DESK_ROOM, set={"tools": []})
    async with desk.engine.begin() as conn:  # as it is of a tool server that came later
        await conn.execute(sa.text(
            "DELETE FROM tool_permit WHERE resource_key = :key AND tool_server = 'maps'"),
            {"key": DESK_ROOM.key})
    assert said(await desk.ask("top", "change_resource", subject=CLUB_SERVER, set={
        "tools": ["weather", "trains", "maps"], "ambient": True, "name": "The server"})) == DONE

    server = await desk.shown("clubber", CLUB_SERVER)
    assert server["server"] == {"takes_new_channels": True, "ambient": True,
                                "location_disclosure": True, "tools": ["maps", "trains", "weather"]}
    assert (await desk.shown("clubber", DESK_ROOM))["settings"]["tools"] == []
    assert (await desk.shown("clubber", TOPIC))["settings"]["tools"] == [
        "maps", "trains", "weather"]


async def test_a_channel_nobody_set_anything_on_can_be_set_and_only_it_is_written(desk):
    before = await desk.record.read()
    plans = room_address("discord", f"{CLUB}/100000000000003001")
    assert said(await desk.ask(
        "clubber", "change_resource", subject=plans, set={"proactive": True})) == DONE
    after = await desk.record.read()
    assert {room.key for room in after.rooms ^ before.rooms} == {plans.key}
    # Two channels are called so. It keeps the label that told it apart.
    assert (await _row(desk, plans)).label == "plans (Summer)"
    async with desk.engine.begin() as conn:  # one that the listing gave since the import
        for table in ("platform_address", "room"):
            await conn.execute(sa.text(f"DELETE FROM {table} WHERE "  # noqa: S608 - two names above
                                       f"{'room_key' if table != 'room' else 'key'} = :key"),
                               {"key": TOPIC.key})
        await conn.execute(sa.text("DELETE FROM resource WHERE key = :key"), {"key": TOPIC.key})
    assert said(await desk.ask(
        "clubber", "change_resource", subject=TOPIC, set={"proactive": True})) == DONE
    assert (await _row(desk, TOPIC)).proactive


async def test_a_server_that_takes_no_new_channel_keeps_those_it_has(desk):
    names = {room.primary_id: room.label for room in desk.policy.rooms()
             if room.primary_id.startswith(CLUB)}
    before = await desk.may("ada", Action.VIEW, TOPIC)
    assert said(await desk.ask("clubber", "change_resource", subject=CLUB_SERVER, set={
        "takes_new_channels": False})) == DONE
    assert {room.primary_id: room.label for room in desk.policy.rooms()
            if room.primary_id.startswith(CLUB)} == names
    # What stands on the server goes on counting for its rooms.
    assert before is await desk.may("ada", Action.VIEW, TOPIC) is Verdict.ALLOWED
    assert (await desk.shown("clubber", TOPIC))["parent"] == resource_id(CLUB_SERVER)

    listing = desk.policy.current._channels
    channels = {guild: dict(listing.guild_channels(guild_id=guild)) for guild in (CLUB, LAB)}
    new = "100000000000009999"
    channels[CLUB][new] = "fresh"
    desk.policy.swap(replace(desk.policy.current, _channels=type(listing)(channels)))
    assert desk.policy.conversation("discord", f"{CLUB}/{new}") is None
    assert said(await desk.ask("clubber", "change_resource", subject=CLUB_SERVER, set={
        "takes_new_channels": True})) == DONE
    assert desk.policy.conversation("discord", f"{CLUB}/{new}") is not None


@pytest.mark.parametrize(("place", "settings", "reason"), [
    (MATCH, {"name": "board"}, "name_taken"),
    (MATCH, {"name": "Signal"}, "names_a_network"),
    (MATCH, {"name": None}, "no_name"),
    (MATCH, {"ambient": None}, "not_a_setting"),
    (MATCH, {"tools": ["shell"]}, "not_a_setting"),
    (MATCH, {"takes_new_channels": True}, "not_a_setting"),
    (CLUB_SERVER, {"home_room": True}, "not_a_setting"),
    (CLUBS, {"ambient": True}, "not_a_setting"),
])
async def test_a_setting_that_does_not_fit_is_refused_in_a_word(desk, place, settings, reason):
    before = await desk.record.read()
    assert said(await desk.ask("top", "change_resource", subject=place, set=settings)) == (
        "rejected", reason)
    assert await desk.record.read() == before


# --- adding, and the sign from inside -------------------------------------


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
    assert (await inside(desk, "granter", told)).reason == "not_allowed"
    asked = await inside(desk, "clubber", told)
    assert asked.reason == "unconfirmed" and asked.effects.new_people is None
    assert (await inside(desk, "clubber", replace(told, confirmed=True))).outcome.value == (
        "complete")
    held = desk.policy.conversation("whatsapp", NEW_GROUP)
    assert (held.label, held.unit, held.ambient, held.tools) == (
        "Late crew", "club", False, frozenset())
    # Whoever registered it may not manage grants, so nobody was let in with it.
    assert await desk.may(None, Action.SPEAK, NEW_ROOM) is Verdict.DENIED
    assert "waiting" not in await desk.shown("clubber", room)


async def inside(desk: Desk, person: str, told: SaidInside):
    account, = (one for one in await desk.services.bindings.bound_accounts((person,)))
    identifier, = account.identifiers
    desk.identities.identities.setdefault(person, {"state": "active"})
    return await desk.operations.said_inside(RoomAuthentication(
        "bridge", str(uuid4()), identifier, datetime.now(UTC)), told)


async def test_a_room_nobody_added_is_registered_by_the_words_said_in_it(desk):
    told = SaidInside("whatsapp", NEW_GROUP, "Match day", resource_id(CLUBS), closed=True,
                      confirmed=True)
    assert (await inside(desk, "top", replace(told, unit=None))).reason == "no_such_unit"
    assert (await inside(desk, "top", told)).outcome.value == "complete"
    held = desk.policy.conversation("whatsapp", NEW_GROUP)
    # Another room of the unit has that name, which keeps this one out no more than none would.
    assert held.label.startswith("Match day (") and held.unit == "club"
    assert await desk.may(None, Action.SPEAK, NEW_ROOM) is Verdict.ALLOWED
    assert await desk.may(None, Action.VIEW, NEW_ROOM) is Verdict.DENIED


async def test_a_member_list_that_shows_whoever_added_it_is_a_sign(desk):
    await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP, unit=CLUBS,
                   name="Late crew", confirmed=True)
    key = "whatsapp", NEW_GROUP
    assert await desk.operations.seen_inside() == 0
    desk.lists.held[key] = MemberList(frozenset({"ada"}))
    assert await desk.operations.seen_inside() == 0
    assert desk.policy.conversation(*key) is None
    desk.lists.held[key] = MemberList(frozenset({"ada", "clubber"}))
    assert await desk.operations.seen_inside() == 1
    assert desk.policy.conversation(*key).label == "Late crew"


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
    assert said(await desk.ask("clubber", "add_room", platform="whatsapp", native_id=NEW_GROUP,
                               unit=CLUBS)) == DONE


async def test_an_added_server_waits_and_takes_only_the_channels_it_is_given(desk):
    server, channel = space_address("discord", SERVER), "100000000000000301"
    assert said(await desk.ask("top", "add_space", platform="discord", native_id=SERVER,
                               unit=LABS, name="New one", confirmed=True)) == DONE
    assert (await desk.shown("top", server))["server"]["takes_new_channels"] is False
    given = {"platform": "discord", "native_id": f"{SERVER}/{channel}", "unit": LABS}
    assert said(await desk.ask("top", "add_room", **given)) == ("rejected", "no_such_place")
    desk.lists.held["discord", SERVER] = MemberList(frozenset({"top"}))
    assert await desk.operations.seen_inside() == 1
    # Nora is in the server, so a channel of it waits for no other sign.
    assert said(await desk.ask("top", "add_room", **given, name="Lobby")) == DONE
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


# --- taking away and bringing back ----------------------------------------


async def test_a_room_taken_away_says_first_what_ends_and_does_not_come_back_by_itself(desk):
    async with desk.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO reminders (id, requester_person_id, platform, conversation_id, "
            "conversation_type, text, created_at, due_at, due_tick, state) "
            "SELECT gen_random_uuid(), 'ada', 'discord', :room, 'group', 'x', now(), due, "
            "ceil(extract(epoch from due) * 1000 / 60000)::bigint, state "
            "FROM (VALUES (date_trunc('minute', now()) + interval '1 day', 'pending'), "
            "(date_trunc('minute', now()), 'done')) AS v (due, state)"),
            {"room": f"{CLUB}/{DESK_ROOM.key.rpartition('/')[2]}"})
    await desk.give(allow("bo", Action.SPEAK, DESK_ROOM, Effect.DENY))
    before = await desk.record.read()
    op = str(uuid4())
    asked = await desk.ask("clubber", "remove_resource", subject=DESK_ROOM, op=op)
    assert said(asked) == ASKED and await desk.record.read() == before
    assert asked["payload"]["effects"] == {
        "new_people": 0, "anyone_loses": ["speak", "view"], "listed_people_lose": 0,
        "reminders": 1, "home_room": False, "room_count": 0, "history_stays": False}
    assert said(await desk.ask(
        "clubber", "remove_resource", subject=DESK_ROOM, op=op, confirmed=True)) == DONE

    where = "discord", f"{CLUB}/{DESK_ROOM.key.rpartition('/')[2]}"
    assert desk.policy.conversation(*where) is None  # though its server still lists it
    held = await desk.services.statements.all_statements()
    assert not [one for one in held if one.resource == DESK_ROOM and one.subject is ANYONE]
    assert allow("bo", Action.SPEAK, DESK_ROOM, Effect.DENY) in held
    gone = await desk.shown("clubber", DESK_ROOM)
    assert gone["removed"] and gone["name"] == "Help desk"
    assert said(await desk.ask("clubber", "change_resource", subject=DESK_ROOM, set={
        "proactive": True})) == ("denied", "not_allowed")

    back = await desk.ask("clubber", "restore_resource", subject=DESK_ROOM, confirmed=True)
    assert said(back) == DONE
    room = desk.policy.conversation(*where)
    assert (room.label, room.proactive) == ("Help desk", False)
    assert await desk.may("bo", Action.SPEAK, DESK_ROOM) is Verdict.DENIED
    assert await desk.may(None, Action.SPEAK, DESK_ROOM) is Verdict.DENIED


async def test_a_group_chat_brought_back_waits_and_starts_clean(desk):
    listed = Statement(allow("bo", Action.VIEW, MATCH).subject, Action.VIEW, MATCH, Effect.ALLOW,
                       derived_from("sync:x"))
    await desk.give(listed)
    assert said(await desk.ask("clubber", "remove_resource", subject=MATCH, confirmed=True)) == DONE
    assert listed in await desk.services.statements.all_statements()
    # Added again by its id it is the same room, and not a second one.
    asked = await desk.ask("clubber", "add_room", platform="whatsapp",
                           native_id="120360000000000001@g.us", unit=CLUBS)
    assert said(asked) == ASKED and asked["payload"]["effects"]["listed_people_lose"] == 1
    assert said(await desk.ask("clubber", "add_room", platform="whatsapp", confirmed=True,
                               native_id="120360000000000001@g.us", unit=CLUBS)) == DONE
    assert listed not in await desk.services.statements.all_statements()
    assert (await _row(desk, MATCH)).state == "waiting"


async def test_the_name_of_a_room_that_is_gone_is_free_for_another(desk):
    await desk.ask("clubber", "remove_resource", subject=MATCH, confirmed=True)
    assert said(await desk.ask(
        "clubber", "change_resource", subject=BOARD, set={"name": "Match day"})) == DONE
    assert (await _row(desk, MATCH)).label is None


async def test_a_server_is_taken_away_with_its_rooms(desk):
    asked = await desk.ask("top", "remove_resource", subject=LAB_SERVER)
    assert asked["payload"]["effects"]["room_count"] == len(
        [room for room in desk.policy.rooms() if room.primary_id.startswith(LAB)])
    assert said(await desk.ask("top", "remove_resource", subject=LAB_SERVER, confirmed=True)) == (
        DONE)
    assert not [room for room in desk.policy.rooms() if room.primary_id.startswith(LAB)]


async def test_what_was_taken_away_comes_back_only_where_it_was(desk):
    assert said(await desk.ask("top", "restore_resource", subject=MATCH)) == (
        "rejected", "not_removed")
    before = {room.primary_id for room in desk.policy.rooms() if room.primary_id.startswith(CLUB)}
    for place in (MATCH, DESK_ROOM, CLUB_SERVER):
        assert said(await desk.ask("top", "remove_resource", subject=place, confirmed=True)) == DONE
    assert said(await desk.ask(
        "top", "add_room", platform="whatsapp", native_id="120360000000000001@g.us", unit=LABS,
        confirmed=True)) == ("rejected", "other_unit")
    assert said(await desk.ask("top", "restore_resource", subject=DESK_ROOM, confirmed=True)) == (
        "rejected", "with_its_server")
    assert said(await desk.ask("clubber", "restore_resource", subject=CLUB_SERVER,
                               confirmed=True)) == ("denied", "not_allowed")
    # Its rooms are gone with it, and hold no name meanwhile.
    assert said(await desk.ask("top", "change_resource", subject=TOPIC, revision=revision_of(
        await desk.record.read(), TOPIC), set={"proactive": True})) == ("denied", "not_allowed")
    assert said(await desk.ask(
        "clubber", "change_resource", subject=BOARD, set={"name": "topic 3"})) == DONE
    assert said(await desk.ask(
        "top", "restore_resource", subject=CLUB_SERVER, confirmed=True)) == DONE
    assert said(await desk.ask("top", "change_resource", subject=TOPIC, revision=revision_of(
        await desk.record.read(), TOPIC), set={"proactive": True})) == ("rejected", "waiting")
    desk.lists.held["discord", CLUB] = MemberList(frozenset({"top"}))
    assert await desk.operations.seen_inside() == 1
    # A server that was taken away with its rooms has those again, and none that was gone before.
    back = {room.primary_id for room in desk.policy.rooms() if room.primary_id.startswith(CLUB)}
    assert back == before - {f"{CLUB}/{DESK}"}
    labels = [room.label for room in desk.policy.rooms() if room.unit == "club"]
    assert len(set(labels)) == len(labels) and "topic 3" in labels
    assert said(await desk.ask("top", "restore_resource", subject=DESK_ROOM, confirmed=True)) == (
        DONE)


async def test_nothing_comes_back_into_a_group_that_is_gone(desk):
    unit = (await desk.ask("top", "add_unit", name="Short lived"))["payload"]["subject"]
    room = (await desk.ask("top", "add_room", platform="whatsapp", native_id=NEW_GROUP, unit=unit,
                           confirmed=True))["payload"]["subject"]
    for gone in (room, unit):
        seen = (await desk.shown("top", gone))["revision"]
        assert said(await desk.ask("top", "remove_resource", subject=gone, revision=seen,
                                   confirmed=True)) == DONE
    seen = (await desk.shown("top", room))["revision"]
    assert said(await desk.ask("top", "restore_resource", subject=room, revision=seen,
                               confirmed=True)) == ("rejected", "no_such_unit")


# --- into another group ---------------------------------------------------


async def test_a_room_moves_and_what_was_said_there_stays(desk):
    asked = await desk.ask("top", "move_resource", subject=BOARD, unit=LABS)
    assert said(asked) == ASKED
    effects = asked["payload"]["effects"]
    assert effects["history_stays"] and effects["home_room"] and effects["new_people"] is None
    assert said(await desk.ask(
        "top", "move_resource", subject=BOARD, unit=LABS, confirmed=True)) == DONE
    assert desk.policy.conversation("telegram", "-1001000000002").unit == "lab-9"
    assert await desk.shown("clubber", BOARD) is None
    assert said(await desk.ask("top", "move_resource", subject=DESK_ROOM, unit=LABS,
                               confirmed=True)) == ("rejected", "with_its_server")


async def test_a_server_moves_with_its_rooms_and_their_names(desk):
    names = {room.primary_id: room.label for room in desk.policy.rooms()
             if room.primary_id.startswith(CLUB)}
    assert said(await desk.ask(
        "top", "move_resource", subject=CLUB_SERVER, unit=LABS, confirmed=True)) == DONE
    assert {room.primary_id: (room.label, room.unit) for room in desk.policy.rooms()
            if room.primary_id.startswith(CLUB)} == {
        key: (name, "lab-9") for key, name in names.items()}


@pytest.mark.parametrize("place", [BOARD, CLUB_SERVER])
async def test_a_move_lifts_no_denial_and_shows_nobody_what_they_could_not_see(desk, place):
    async def moved():
        return said(await desk.ask(
            "top", "move_resource", subject=place, unit=LABS, confirmed=True))

    await desk.give(allow("bo", Action.SPEAK, CLUBS, Effect.DENY))
    assert await moved() == ("rejected", "loses_denial")
    await desk.give(allow("bo", Action.SPEAK, LABS, Effect.DENY),
                    allow("desker", Action.VIEW, LABS))
    assert await moved() == ("rejected", "opens_history")
    await desk.give(allow("desker", Action.VIEW, place, Effect.DENY))
    assert await moved() == DONE


async def test_a_denial_of_a_unit_that_hid_one_room_of_a_server_is_seen(desk):
    # They are allowed in one room, and it was the unit that kept them out of it.
    await desk.give(allow("desker", Action.VIEW, DESK_ROOM),
                    allow("desker", Action.VIEW, CLUBS, Effect.DENY))
    assert said(await desk.ask("top", "move_resource", subject=CLUB_SERVER, unit=LABS,
                               confirmed=True)) == ("rejected", "loses_denial")


# --- who sees and does what -----------------------------------------------


async def test_somebody_of_one_group_sees_and_changes_that_alone(desk):
    await desk.ask("top", "remove_resource", subject=KITCHEN, confirmed=True)
    await desk.ask("top", "add_room", platform="whatsapp", native_id=NEW_GROUP, unit=LABS,
                   confirmed=True)
    held = await desk.everything("clubber")
    shown = set(held)
    assert {resource_id(CLUBS), resource_id(CLUB_SERVER), resource_id(MATCH)} <= shown
    assert not shown & {resource_id(place) for place in (
        HOME, FRIENDS, LABS, LAB_SERVER, TRAVEL, KITCHEN, NEW_ROOM)}
    assert all(item["revision"] for item in held.values())
    assert {resource_id(KITCHEN), resource_id(NEW_ROOM)} <= set(await desk.everything("top"))
    for place in (TRAVEL, KITCHEN, NEW_ROOM, LAB_SERVER, LABS):
        for kind, more in (("remove_resource", {"confirmed": True}),
                           ("restore_resource", {"confirmed": True}),
                           ("change_resource", {"set": {"name": "Mine"}})):
            assert said(await desk.ask("clubber", kind, subject=place, **more)) == (
                "denied", "not_allowed")
    # Of one room alone, and not of what it takes from another.
    assert set(await desk.everything("desker")) == {resource_id(DESK_ROOM)}
    assert said(await desk.ask("desker", "change_resource", subject=DESK_ROOM, set={
        "purpose": "Ours"})) == DONE
    assert said(await desk.ask("desker", "change_resource", subject=DESK_ROOM, set={
        "home_room": True})) == ("denied", "not_allowed")


async def test_whoever_looks_after_something_else_is_told_no_more_than_before(desk):
    shown = await desk.shown("granter", DESK_ROOM)
    assert "settings" in shown
    assert not {"revision", "label", "own", "server", "waiting", "removed"} & set(shown)
    assert said(await desk.ask("granter", "change_resource", subject=DESK_ROOM, set={
        "name": "Mine"})) == ("denied", "not_allowed")
    top = await desk.shown("top", HOME)
    assert [one["id"] for one in top["tool_servers"]] == ["maps", "trains", "weather"]


async def test_a_denial_on_a_room_that_was_taken_away_counts_for_who_brings_it_back(desk):
    await desk.give(allow("clubber", Action.MANAGE_ROOMS, MATCH, Effect.DENY))
    assert await desk.shown("clubber", MATCH) is None
    await desk.ask("top", "remove_resource", subject=MATCH, confirmed=True)
    assert await desk.shown("clubber", MATCH) is None
    assert said(await desk.ask("clubber", "restore_resource", subject=MATCH,
                               confirmed=True)) == ("denied", "not_allowed")


async def test_a_change_made_meanwhile_refuses_the_next_and_tells_how_it_is(desk):
    seen = (await desk.shown("clubber", MATCH))["revision"]
    first = await desk.ask("top", "change_resource", subject=MATCH, set={"proactive": True})
    for kind, more in (("change_resource", {"set": {"proactive": False}}),
                       ("remove_resource", {"confirmed": True})):
        late = await desk.ask("clubber", kind, subject=MATCH, revision=seen, **more)
        assert said(late) == ("rejected", "stale_revision")
        assert late["payload"]["revision"] == first["payload"]["revision"]
    # Another room is none of it, and neither is what its server has.
    other = (await desk.shown("clubber", DESK_ROOM))["revision"]
    await desk.ask("clubber", "change_resource", subject=CLUB_SERVER, set={"ambient": True})
    assert (await desk.shown("clubber", DESK_ROOM))["revision"] == other


async def test_two_changes_at_once_are_one_after_the_other(desk):
    revision = (await desk.shown("clubber", MATCH))["revision"]
    answers = await asyncio.gather(*(desk.ask(
        person, "change_resource", subject=MATCH, revision=revision, set={"name": name})
        for person, name in (("top", "One"), ("clubber", "Two"))))
    assert sorted(map(said, answers)) == [DONE, ("rejected", "stale_revision")]


async def test_an_operation_is_read_back_by_whoever_made_it_and_sent_twice_is_one(desk):
    op = str(uuid4())
    told = {"subject": MATCH, "revision": (await desk.shown("clubber", MATCH))["revision"],
            "set": {"proactive": True}, "op": op}
    first = await desk.ask("clubber", "change_resource", **told)
    before = await desk.journaled()
    again = await desk.ask("clubber", "change_resource", **told)
    assert said(first) == said(again) == DONE and await desk.journaled() == before
    assert said(await desk.ask("clubber", "change_resource", **{
        **told, "set": {"proactive": False}})) == ("rejected", "operation_conflict")
    for person, outcome in (("clubber", "ok"), ("top", "nothing_found")):
        response = await desk.client.get(
            f"{OPERATIONS}/{op}", headers={"Authorization": f"Bearer token-{person}"})
        assert (await response.json())["outcome"] == outcome
    async with desk.engine.connect() as conn:
        actor, recorded = (await conn.execute(sa.text(
            "SELECT m.actor, m.kind FROM managed_operation m JOIN resource r USING (operation_id) "
            "WHERE r.key = :key"), {"key": MATCH.key})).one()
    assert (actor, recorded) == ("clubber", "change_resource")


async def test_until_it_is_in_force_nobody_is_answered_from_the_old_tree(desk):
    assert await desk.may("cy", Action.SPEAK, MATCH) is Verdict.ALLOWED
    desk.grants.away = True
    answer = await desk.ask(
        "top", "move_resource", subject=MATCH, unit=LABS, confirmed=True)
    assert said(answer) == ("incomplete", None)
    assert await desk.may("cy", Action.SPEAK, MATCH) is Verdict.UNAVAILABLE
    desk.grants.away = False
    await desk.operations.settle()
    assert await desk.may("cy", Action.SPEAK, MATCH) is Verdict.ALLOWED
    assert desk.policy.conversation("whatsapp", "120360000000000001@g.us").unit == "lab-9"


async def test_a_change_needs_a_fresh_and_strong_proof(desk):
    token = "token-clubber"  # noqa: S105 — synthetic test fixture
    session = desk.sessions.by_token[token]
    desk.sessions.by_token[token] = replace(session, proofs=(
        SessionProof(datetime.now(UTC) - timedelta(days=1), second_factor=True),))
    body = {"id": str(uuid4()), "kind": "change_resource", "subject": resource_id(MATCH),
            "revision": (await desk.shown("clubber", MATCH))["revision"], "set": {"name": "Late"}}
    status, answer = await desk.post("clubber", body)
    assert (status, answer["error"]) == (403, "fresh_proof_required")
    desk.sessions.by_token[token] = session
    desk.sessions.strong["clubber"] = frozenset()
    status, answer = await desk.post("clubber", body)
    assert said(answer) == ("denied", "no_second_factor")
    assert (await _row(desk, MATCH)).label == "Match day"


# --- while the host's file holds the rooms --------------------------------


async def test_with_the_file_every_change_is_refused_with_that_word_and_nothing_moves(
    clean_pg_url, tmp_path, aiohttp_client,
):
    async with open_desk(clean_pg_url, tmp_path, aiohttp_client, by_rows=False) as desk:
        await desk.services.statements.change(
            add=[allow("top", action, HOME) for action in (
                Action.MANAGE_ROOMS, Action.MANAGE_GRANTS)], operation_id="given")
        await desk.services.authority.publish()
        rows, journaled = await desk.record.read(), await desk.journaled()
        statements = await desk.services.statements.all_statements()
        shown = await desk.shown("top", MATCH)
        assert shown["actions"] == ["manage_grants", "manage_rooms"] and "revision" not in shown
        # Not even a proof is asked for.
        token = "token-top"  # noqa: S105 — synthetic test fixture
        desk.sessions.by_token[token] = replace(desk.sessions.by_token[token], proofs=())
        for kind, told in (
            ("add_unit", {"name": "New"}),
            ("add_room", {"platform": "whatsapp", "native_id": NEW_GROUP, "unit": CLUBS}),
            ("add_space", {"platform": "discord", "native_id": SERVER, "unit": CLUBS}),
            ("change_resource", {"subject": MATCH, "set": {"name": "New"}}),
            ("move_resource", {"subject": MATCH, "unit": LABS, "confirmed": True}),
            ("remove_resource", {"subject": MATCH, "confirmed": True}),
            ("restore_resource", {"subject": MATCH, "confirmed": True}),
        ):
            assert said(await desk.ask("top", kind, **told)) == ("rejected", "at_host"), kind
        inside_too = await inside(desk, "top", SaidInside(
            "whatsapp", NEW_GROUP, "New", resource_id(CLUBS), confirmed=True))
        assert inside_too.reason == "at_host" and await desk.operations.seen_inside() == 0
        assert await desk.record.read() == rows and await desk.journaled() == journaled
        assert await desk.services.statements.all_statements() == statements
        assert desk.rereads == []
