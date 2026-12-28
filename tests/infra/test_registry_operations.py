"""Groups, servers and rooms changed over the door: whoever may manage them does, sees that alone,
and is told of what changed meanwhile, and no change lets anybody in to more or loses a denial."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Statement,
    derived_from,
)
from nora.domain.api import Caller, CallerKind
from nora.domain.authentication import SessionProof
from nora.domain.managed import (
    Verdict,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import room_address
from nora.people import RegistryReads
from nora.people.adapters.registry_api import managed_fields
from nora.people.app.management_reach import read_reach, resource_id
from nora.people.app.registry_inside import SaidInside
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
    allow,
    inside,
    open_desk,
    row_on,
    said,
)
from tests.unit.registry_shape import CLUB, DESK, LAB

DONE = ("complete", None)
ASKED = ("rejected", "unconfirmed")
NEW_ROOM = room_address("whatsapp", NEW_GROUP)
SERVER = "100000000000000300"


@pytest.fixture
async def desk(clean_pg_url, tmp_path, aiohttp_client):
    async with open_desk(clean_pg_url, tmp_path, aiohttp_client) as held:
        yield held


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
    assert (await row_on(desk, plans)).label == "plans (Summer)"
    async with desk.engine.begin() as conn:  # one that the listing gave since the import
        for table in ("platform_address", "room"):
            await conn.execute(sa.text(f"DELETE FROM {table} WHERE "  # noqa: S608 - two names above
                                       f"{'room_key' if table != 'room' else 'key'} = :key"),
                               {"key": TOPIC.key})
        await conn.execute(sa.text("DELETE FROM resource WHERE key = :key"), {"key": TOPIC.key})
    assert said(await desk.ask(
        "clubber", "change_resource", subject=TOPIC, set={"proactive": True})) == DONE
    assert (await row_on(desk, TOPIC)).proactive


@pytest.mark.parametrize("named", ["statement", "membership"])
async def test_a_channel_that_came_later_and_is_named_somewhere_stops_no_change(desk, named):
    async with desk.engine.begin() as conn:  # it is listed, and has no row since the import
        for table in ("platform_address", "room"):
            await conn.execute(sa.text(f"DELETE FROM {table} WHERE "  # noqa: S608 - two names above
                                       f"{'room_key' if table != 'room' else 'key'} = :key"),
                               {"key": TOPIC.key})
        await conn.execute(sa.text("DELETE FROM resource WHERE key = :key"), {"key": TOPIC.key})
    if named == "statement":
        await desk.give(allow("bo", Action.SPEAK, TOPIC))
    else:
        await desk.services.bindings.set_membership(person_id="bo", member=True, source="test",
            scope=Scope(ScopeKind.ROOM, room_scope_id("discord", f"{CLUB}/100000000000001003")))
    assert said(await desk.ask(
        "clubber", "change_resource", subject=MATCH, set={"proactive": True})) == DONE
    row = await row_on(desk, TOPIC)
    # It is still as its server's listing gives it.
    assert (row.label, row.ambient, row.state) == (None, None, "active")
    assert desk.policy.conversation("discord", f"{CLUB}/100000000000001003").label == "topic 3"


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

    recorded = desk.services.topology._recorded
    listing = recorded._channels
    channels = {guild: dict(listing.guild_channels(guild_id=guild)) for guild in (CLUB, LAB)}
    new = "100000000000009999"
    channels[CLUB][new] = "fresh"
    recorded._channels = type(listing)(channels)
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
        "others_can_join": False, "gained": [], "lost": [],
        "digest": asked["payload"]["effects"]["digest"],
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
    assert (await row_on(desk, MATCH)).state == "waiting"


async def test_the_name_of_a_room_that_is_gone_is_free_for_another(desk):
    await desk.ask("clubber", "remove_resource", subject=MATCH, confirmed=True)
    assert said(await desk.ask(
        "clubber", "change_resource", subject=BOARD, set={"name": "Match day"})) == DONE
    assert (await row_on(desk, MATCH)).label is None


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
    assert len(await desk.services.signs_from_inside.reconcile()) == 1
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


async def test_a_server_brought_back_has_its_rooms_as_closed_as_new_ones(desk):
    assert said(await desk.ask("top", "change_resource", subject=DESK_ROOM, set={
        "ambient": True, "location_disclosure": True, "tools": ["maps"], "proactive": True,
        "purpose": "Ask here"})) == DONE
    await desk.ask("top", "remove_resource", subject=CLUB_SERVER, confirmed=True)
    # Added again by its id it is the same server, by the name it is given now.
    assert said(await desk.ask("top", "add_space", platform="discord", native_id=CLUB, unit=CLUBS,
                               name="Second try", confirmed=True)) == DONE
    desk.lists.held["discord", CLUB] = MemberList(frozenset({"top"}))
    assert len(await desk.services.signs_from_inside.reconcile()) == 1
    assert (await desk.shown("top", CLUB_SERVER))["label"] == "Second try"
    shown = await desk.shown("top", DESK_ROOM)
    assert shown["settings"] == {
        "purpose": "Ask here", "ambient": False, "tools": [], "location_disclosure": False,
        "home_room": False, "proactive": False, "voice": False}
    assert (shown["label"], shown["own"]) == ("Help desk", [])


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


async def test_a_move_says_what_somebody_may_do_there_from_then_on_and_what_no_longer(desk):
    await desk.give(allow("bo", Action.SPEAK, LABS), allow("bo", Action.MANAGE_GRANTS, LABS),
                    allow("desker", Action.MANAGE_MEMBERS, CLUBS))
    effects = (await desk.ask("top", "move_resource", subject=MATCH, unit=LABS))[
        "payload"]["effects"]
    assert effects["gained"] == ["manage_grants", "speak"]
    assert {"manage_members", "manage_rooms"} <= set(effects["lost"])
    assert "speak" not in effects["lost"]  # anyone may speak in this room, whatever it lies in


async def test_nothing_is_put_into_a_group_that_was_taken_away(desk):
    unit = (await desk.ask("top", "add_unit", name="Short lived"))["payload"]["subject"]
    seen = (await desk.shown("top", unit))["revision"]
    assert said(await desk.ask("top", "remove_resource", subject=unit, revision=seen)) == DONE
    for kind, told in (("move_resource", {"subject": MATCH}),
                       ("add_room", {"platform": "whatsapp", "native_id": NEW_GROUP}),
                       ("add_space", {"platform": "discord", "native_id": SERVER})):
        assert said(await desk.ask("top", kind, unit=unit, confirmed=True, **told)) == (
            "rejected", "no_such_unit"), kind


async def test_a_yes_counts_for_the_effects_that_were_told_and_for_no_others(desk):
    body = {"id": str(uuid4()), "kind": "remove_resource", "subject": resource_id(DESK_ROOM),
            "revision": (await desk.shown("clubber", DESK_ROOM))["revision"]}
    _, told = await desk.post("clubber", body)
    yes = told["payload"]["effects"]["digest"]
    # What anyone may do there was taken back meanwhile: that is another question.
    await desk.services.statements.change(
        release=[Statement(ANYONE, Action.SPEAK, DESK_ROOM, Effect.ALLOW)],
        operation_id="meanwhile")
    _, again = await desk.post("clubber", {**body, "confirmed": yes})
    assert said(again) == ASKED and again["payload"]["effects"]["digest"] != yes
    other = {**body, "id": str(uuid4()), "confirmed": again["payload"]["effects"]["digest"]}
    assert said((await desk.post("clubber", other))[1]) == ASKED  # and it is for one request
    _, done = await desk.post(
        "clubber", {**body, "confirmed": again["payload"]["effects"]["digest"]})
    assert said(done) == DONE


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
    for name in ("home_room", "voice"):
        assert said(await desk.ask("desker", "change_resource", subject=DESK_ROOM, set={
            name: True})) == ("denied", "not_allowed")


async def test_whoever_looks_after_a_server_takes_nothing_from_the_rooms_beside_it(desk):
    assert (await desk.shown("clubber", BOARD))["settings"]["home_room"]
    assert said(await desk.ask("server", "change_resource", subject=DESK_ROOM, set={
        "home_room": True})) == ("denied", "not_allowed")
    assert (await desk.shown("clubber", BOARD))["settings"]["home_room"]
    # The voice is one of the server's own.
    assert said(await desk.ask("server", "change_resource", subject=DESK_ROOM, set={
        "voice": True})) == DONE


async def test_a_denial_on_a_server_counts_for_a_channel_added_to_it(desk):
    channel = {"platform": "discord", "native_id": f"{CLUB}/100000000000008888", "unit": CLUBS,
               "name": "Den"}
    # A server that takes new channels has every one that it shows her.
    assert said(await desk.ask("clubber", "add_room", **channel)) == ("rejected", "no_such_place")
    await desk.ask("clubber", "change_resource", subject=CLUB_SERVER, set={
        "takes_new_channels": False})
    assert said(await desk.ask("clubber", "add_room", **channel)) == ASKED
    await desk.give(allow("clubber", Action.MANAGE_ROOMS, CLUB_SERVER, Effect.DENY))
    assert said(await desk.ask("clubber", "add_room", **channel)) == ("rejected", "no_such_place")


async def test_whoever_looks_after_something_else_is_told_no_more_than_before(desk):
    shown = await desk.shown("granter", DESK_ROOM)
    assert "settings" in shown
    assert not {"revision", "label", "own", "server", "waiting", "removed"} & set(shown)
    assert said(await desk.ask("granter", "change_resource", subject=DESK_ROOM, set={
        "name": "Mine"})) == ("denied", "not_allowed")
    top = await desk.shown("top", HOME)
    assert [one["id"] for one in top["tool_servers"]] == ["maps", "trains", "weather"]


@pytest.mark.parametrize("taken", [False, True])
async def test_a_group_says_that_words_put_a_room_there_only_where_they_are_heard(desk, taken):
    assert "words_inside" not in await desk.shown("top", CLUBS)  # nobody hears them yet
    services, caller = desk.services, Caller(CallerKind.PERSON, "top")
    _, reach = await read_reach(
        caller, topology=services.topology, authority=services.authority)
    _, told = await RegistryReads(
        services.topology, services.bindings, services.statements, {}, words_inside=taken,
    ).told(caller, reach)
    kinds = {item.kind for item in reach.resources
             if managed_fields(told.get(item.id)).get("words_inside")}
    assert kinds == ({"unit"} if taken else set())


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
    await desk.services.reconcile()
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
    assert (await row_on(desk, MATCH)).label == "Match day"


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
            "whatsapp", NEW_GROUP, "New", resource_id(CLUBS)))
        assert inside_too.reason == "at_host"
        assert await desk.services.signs_from_inside.reconcile() == ()
        assert await desk.record.read() == rows and await desk.journaled() == journaled
        assert await desk.services.statements.all_statements() == statements
