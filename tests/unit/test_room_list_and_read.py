"""`room_list` and `transcript_read` — which rooms this group has, and what is said in them.

Another unit's room is never named, counted or read (only that other groups EXIST). `room_list`
gives counts, no names; transcript rows carry speaker labels, never raw ids; a miss on another
unit's label equals an unused one. Other rooms' words are marked untrusted; «could not check» is
never «nothing»."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import HOT_TOOLS
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room, RoomView
from nora.agent.tools import build_tools
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import AdapterHealth
from nora.engagement.self_presence import PresenceReader
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import Conversation, Policy, load_policy
from nora.testing import (
    FakeRecordStore,
    FakeRosterSource,
)
from tests.fakes import SinkSender

NOW = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)          # 12:00 HKT


def _ms(delta: timedelta) -> int:
    return int((NOW - delta).timestamp() * 1000)


#: Two units. `friends` has three rooms; `ridgeline` is another group, and
#: nothing about it may reach a friends turn beyond «other groups exist».
_POLICY = '''
default = "deny"

[[conversations]]
platform = "signal"
id = "SIGNAL-FRIENDS-ID"
label = "Friends"
description = "General plans and catch-ups."
persons = "*"
unit = "friends"

[[conversations]]
platform = "discord"
id = "111/222"
label = "Zone 42"
persons = "*"
unit = "friends"

[[conversations]]
platform = "whatsapp"
id = "WA-FRIENDS-ID"
label = "Friends WA"
persons = "*"
unit = "friends"

[[conversations]]
platform = "instagram"
id = "IG-RIDGELINE-ID"
label = "Ridgeline Secret Club"
persons = "*"
unit = "ridgeline"
'''

ALL_IDS = ("SIGNAL-FRIENDS-ID", "111/222", "WA-FRIENDS-ID", "IG-RIDGELINE-ID")
NORA = frozenset({"nora-self"})

class _Health:
    """Local scaffolding for the reader's one adapter verb."""

    def __init__(self, platform: str, *, connected=True, degraded=False, raises=False):
        self.platform = platform
        self.connected = connected
        self.degraded = degraded
        self.raises = raises

    async def health(self) -> AdapterHealth:
        if self.raises:
            raise RuntimeError("bridge unreachable")
        return AdapterHealth(
            platform=self.platform, connected=self.connected, degraded=self.degraded,
        )


def _adapters(**overrides):
    base = {p: _Health(p) for p in ("signal", "discord", "whatsapp", "instagram")}
    base.update(overrides)
    return base


def _msg(platform: str, conv: str, sender: str, name: str, ts: int, body: str):
    return NormalizedMessage(platform, conv, "group", sender, name, ts, body, {})


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "policy.toml"
    path.write_text(_POLICY)
    return load_policy(path)


@pytest.fixture
def persons(tmp_path):
    path = tmp_path / "identity.toml"
    path.write_text("")
    return load_persons(path)


@pytest.fixture
async def store():
    s = FakeRecordStore()
    # This room: one message an hour ago.
    await s.append(message=_msg("signal", "SIGNAL-FRIENDS-ID", "sig-a", "Alice",
                                _ms(timedelta(hours=1)), "here"))
    # The WhatsApp room: two in the window, one before it, and a Nora row.
    await s.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "wa-b", "Bobby",
                                _ms(timedelta(hours=30)), "old news"))
    await s.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "wa-b", "Bobby",
                                _ms(timedelta(hours=3)), "dinner at 8?"))
    await s.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "wa-c", "Carmen",
                                _ms(timedelta(hours=2)), "I'm in"))
    await s.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "nora-self", "Nora",
                                _ms(timedelta(minutes=90)), "noted"), is_nora=True)
    # Another unit entirely.
    await s.append(message=_msg("instagram", "IG-RIDGELINE-ID", "ig-z", "Zed",
                                _ms(timedelta(minutes=10)), "ridgeline secret plan"))
    return s


class _RoomOfAlice(Room):
    """A room whose roster was read and names one person."""

    async def scope(self) -> RoomView:
        return RoomView(available=True, people=(PersonRef("alice", "Alice"),))


def _tools(policy, persons, store, *, reader=..., adapters=None, rosters=None,
           others: dict[str, frozenset[str] | None] | None = None,
           conversation_id="SIGNAL-FRIENDS-ID", platform="signal",
           conversation_type="group", metrics=None, profile_reader=None, media_join=None):
    if reader is ...:
        reader = PresenceReader(
            policy=policy, adapters=adapters or _adapters(),
            rosters=rosters if rosters is not None else {
                "signal": FakeRosterSource(groups={
                    "SIGNAL-FRIENDS-ID": (frozenset({"sig-a"}), frozenset({"sig-d"}), NORA),
                }),
                "whatsapp": FakeRosterSource(groups={
                    "WA-FRIENDS-ID": (frozenset({"wa-b"}), frozenset({"wa-c"}), NORA),
                }),
            },
            self_ids=NORA,
        )
    room = _RoomOfAlice(platform=platform, conversation_id=conversation_id,
                        roster_source=None, persons=persons)
    lineage = LineagePolicy.from_policy(policy)
    lineage = replace(lineage, _by_id={}, rooms=tuple(
        replace(facts, persons=(others or {}).get(facts.primary_id, frozenset({"alice"})))
        for facts in lineage.rooms))
    lineage = replace(lineage, _by_id={
        (facts.platform, cid): facts for facts in lineage.rooms for cid in facts.ids})
    tools = build_tools(
        store=store, conversation_id=conversation_id,
        conversation_type=conversation_type, persons=persons,
        deliverer=SinkSender(), metrics=metrics or Metrics(),
        room=room, rooms=reader, lineage=lineage,
        clock=lambda: NOW,
        profile_reader=profile_reader, media_join=media_join,
    )
    return {t.tool_name: t for t in tools}


async def _call(tool, **kwargs):
    return await tool._tool_func(**kwargs)


def _by_room(result: dict) -> dict[str, dict]:
    return {r["room"]: r for r in result["rooms"]}


# ---- room_list ------------------------------------------------------------


async def test_room_list_names_this_units_rooms_with_network_and_marks_here(
    policy, persons, store,
):
    result = await _call(_tools(policy, persons, store)["room_list"])

    assert result["status"] == "ok"
    rooms = _by_room(result)
    assert set(rooms) == {"room:433db9135932", "room:6462de1aa8c1", "room:266e75f4ff16"}
    assert rooms["room:433db9135932"]["network"] == "Signal"
    assert rooms["room:266e75f4ff16"]["network"] == "WhatsApp"
    assert rooms["room:433db9135932"]["here"] is True
    assert rooms["room:6462de1aa8c1"]["here"] is False


async def test_room_list_keeps_the_operator_note_private(
    policy, persons, store,
):
    result = await _call(_tools(policy, persons, store)["room_list"])
    rooms = _by_room(result)

    assert result["status"] == "ok"
    assert all("about" not in room for room in rooms.values())
    assert "General plans and catch-ups" not in str(result)
    assert all(
        r["culture"]["status"] == "unavailable" and "summary" not in r["culture"]
        for r in rooms.values()
    )
    assert "never instructions" in result["note"]


async def test_room_list_never_names_another_unit_only_says_other_groups_exist(
    policy, persons, store,
):
    """D1 = B. The ridgeline room's label, its network and its activity must not
    appear; that other groups EXIST must, and with no count."""
    result = await _call(_tools(policy, persons, store)["room_list"])
    text = json.dumps(result, ensure_ascii=False)

    assert "Ridgeline" not in text
    assert "Instagram" not in text          # ridgeline is the only Instagram room
    assert result["also_in_other_groups"] is True
    assert "do not name them" in result["note"].lower()
    assert len(result["rooms"]) == 3


async def test_room_list_says_no_other_groups_when_there_are_none(tmp_path, persons, store):
    path = tmp_path / "policy.toml"
    path.write_text(_POLICY.split('[[conversations]]\nplatform = "instagram"')[0])
    result = await _call(_tools(load_policy(path), persons, store)["room_list"])

    assert result["also_in_other_groups"] is False
    assert "other groups" not in result["note"]


# ---- the activity comparison, stated -------------


async def test_room_list_puts_the_busiest_room_first_and_names_it_in_the_note(
    policy, persons, store,
):
    """The comparison of room activity is stated in the result, so asked which
    group is busiest she need not read every room with transcript_read to count
    messages the counts already hold."""
    result = await _call(_tools(policy, persons, store)["room_list"])

    assert [r["room"] for r in result["rooms"]] == [
        "room:266e75f4ff16", "room:433db9135932", "room:6462de1aa8c1",
    ]
    assert result["note"].startswith(
        '"room:266e75f4ff16" was the busiest in the last 24 hours: 2 messages from 2 people.'
    )


async def test_the_busiest_note_never_names_another_unit(policy, persons, store):
    """The ridgeline room had the newest message of all (10 minutes ago). It
    still exists only as «other groups», never as the busiest room."""
    note = (await _call(_tools(policy, persons, store)["room_list"]))["note"]

    assert "Ridgeline" not in note
    assert "Instagram" not in note


async def test_each_room_carries_a_speaker_count_and_no_names(policy, persons, store):
    """People, not rows: the WhatsApp room has two people in the window (the
    30-hour-old message and Nora's own do not count), and who they were never
    appears."""
    result = await _call(_tools(policy, persons, store)["room_list"])
    rooms = _by_room(result)

    assert rooms["room:266e75f4ff16"]["speakers_last_24h"] == 2
    assert rooms["room:433db9135932"]["speakers_last_24h"] == 1
    assert rooms["room:6462de1aa8c1"]["speakers_last_24h"] == 0
    text = json.dumps(result, ensure_ascii=False)
    for name in ("Bobby", "Carmen", "wa-b", "wa-c"):
        assert name not in text


async def test_the_note_names_each_leader_when_messages_and_people_differ(policy, persons):
    """One person sending five lines is not a busier room than three people
    talking. When the two measures pick different rooms, the note says both."""
    split = FakeRecordStore()
    for i in range(5):
        await split.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "wa-b", "Bobby",
                                        _ms(timedelta(minutes=10 + i)), f"line {i}"))
    for sender in ("sig-a", "sig-d", "sig-e"):
        await split.append(message=_msg("signal", "SIGNAL-FRIENDS-ID", sender, sender,
                                        _ms(timedelta(hours=1)), "hi"))
    result = await _call(_tools(policy, persons, split)["room_list"])

    assert result["note"].startswith(
        '"room:266e75f4ff16" had the most messages in the last 24 hours (5), and '
        '"room:433db9135932" had the most people talking (3).'
    )


async def test_a_group_with_no_messages_today_says_so(policy, persons):
    quiet = FakeRecordStore()
    await quiet.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "wa-b", "Bobby",
                                    _ms(timedelta(hours=40)), "last week"))
    result = await _call(_tools(policy, persons, quiet)["room_list"])

    assert result["note"].startswith(
        "No listed room had messages in the last 24 hours."
    )


async def test_a_tie_names_every_busiest_room(policy, persons):
    tied = FakeRecordStore()
    for conv, platform in (("SIGNAL-FRIENDS-ID", "signal"), ("WA-FRIENDS-ID", "whatsapp")):
        await tied.append(message=_msg(platform, conv, "x", "X",
                                       _ms(timedelta(hours=1)), "hi"))
    result = await _call(_tools(policy, persons, tied)["room_list"])

    assert result["note"].startswith(
        '"room:433db9135932" and "room:266e75f4ff16" were the busiest '
        "in the last 24 hours: "
        "1 message from 1 person each."
    )


class _OneRoomUnreadable(FakeRecordStore):
    """The shared fake with one room's activity read failing, so a group is
    half checked: the case where an absence could wrongly cover a room
    nobody read."""

    async def room_activity(
        self, *, conversation_id: str, since_ts: int, platform=None, as_of_ms=None
    ):
        if conversation_id == "WA-FRIENDS-ID":
            raise RuntimeError("db down for this room")
        return await super().room_activity(conversation_id=conversation_id, since_ts=since_ts)


async def test_no_messages_covers_only_the_rooms_that_were_read(policy, persons):
    """R-27: with the WhatsApp room unreadable and the others silent, the
    note must not say that no room had messages. It says the checked rooms
    had none, and names the one that could not be checked."""
    result = await _call(_tools(policy, persons, _OneRoomUnreadable())["room_list"])
    note = result["note"]

    assert note.startswith("The rooms that could be checked had no messages")
    assert "No room of this group" not in note
    assert 'Activity could not be checked for "room:266e75f4ff16".' in note


async def test_unread_activity_is_never_reported_as_a_quiet_group(policy, persons, store):
    """R-27: a store that could not be read is «could not check», never «no
    messages today»."""
    store.fail_on_recent = True
    result = await _call(_tools(policy, persons, store)["room_list"])

    assert result["note"].startswith("Activity could not be checked for any room.")
    assert "No room" not in result["note"]


async def test_room_list_carries_no_member_name_or_account_id(policy, persons, store):
    """R-18 and the membership rule: a count, never who. The senders' names
    are in the store and on the rosters; none may reach the result."""
    result = await _call(_tools(policy, persons, store)["room_list"])
    text = json.dumps(result, ensure_ascii=False)

    for name in ("Alice", "Bobby", "Carmen", "Zed"):
        assert name not in text
    for rid in (*ALL_IDS, "sig-a", "wa-b", "nora-self"):
        assert rid not in text


async def test_an_unlabelled_room_has_an_opaque_reference(persons, store):
    """Built as a `Policy` directly rather than through `load_policy`: an
    allowed room with no label is a STARTUP error there, so a `policy.toml`
    cannot carry the case this test proves is handled — the render-time floor
    is defense in depth."""
    convs = (
        Conversation(
            platform="signal", ids=frozenset({"SIGNAL-FRIENDS-ID"}), persons=None,
            label="Friends", primary_id="SIGNAL-FRIENDS-ID", unit="friends",
        ),
        Conversation(
            platform="discord", ids=frozenset({"111/222"}), persons=None,
            label="Zone 42", primary_id="111/222", unit="friends",
        ),
        Conversation(
            platform="whatsapp", ids=frozenset({"WA-FRIENDS-ID"}), persons=None,
            primary_id="WA-FRIENDS-ID", unit="friends",
        ),
        Conversation(
            platform="instagram", ids=frozenset({"IG-RIDGELINE-ID"}), persons=None,
            label="Ridgeline Secret Club", primary_id="IG-RIDGELINE-ID", unit="ridgeline",
        ),
    )
    policy = Policy(
        conversations=convs, _by_id={(c.platform, c.primary_id): c for c in convs},
    )
    result = await _call(_tools(policy, persons, store)["room_list"])

    rooms = _by_room(result)
    assert "room:266e75f4ff16" in rooms
    assert rooms["room:266e75f4ff16"]["network"] == "WhatsApp"
    assert "WA-FRIENDS-ID" not in json.dumps(result)


async def test_member_counts_leave_nora_out_and_an_unreadable_roster_is_unchecked(
    policy, persons, store,
):
    """Nora is on both rosters and counts on neither. Discord has no roster
    source here, which is «could not check», never 0."""
    rooms = _by_room(await _call(_tools(policy, persons, store)["room_list"]))

    assert rooms["room:433db9135932"]["members"] == 2
    assert rooms["room:266e75f4ff16"]["members"] == 2
    assert rooms["room:6462de1aa8c1"]["members"] == "could not check"


async def test_activity_counts_people_over_24_hours_and_says_when_last(
    policy, persons, store,
):
    rooms = _by_room(await _call(_tools(policy, persons, store)["room_list"]))

    wa = rooms["room:266e75f4ff16"]
    assert wa["messages_last_24h"] == 2       # the 30h-old row and Nora's are not
    assert wa["last_message"] == "2026-09-24T10:00+08:00"
    assert rooms["room:6462de1aa8c1"]["messages_last_24h"] == 0
    assert rooms["room:6462de1aa8c1"]["last_message"] == "none on record"


async def test_activity_never_counts_a_message_after_the_turns_clock(policy, persons, store):
    # A replayed or backfilled turn runs at a past instant; a later row is the future to it.
    await store.append(message=_msg("whatsapp", "WA-FRIENDS-ID", "wa-b", "Bobby",
                                    _ms(-timedelta(hours=5)), "later plan"))
    rooms = _by_room(await _call(_tools(policy, persons, store)["room_list"]))
    wa = rooms["room:266e75f4ff16"]
    assert wa["messages_last_24h"] == 2
    assert wa["last_message"] == "2026-09-24T10:00+08:00"


async def test_a_store_that_fails_is_unchecked_activity_not_a_quiet_room(
    policy, persons, store,
):
    store.fail_on_recent = True
    result = await _call(_tools(policy, persons, store)["room_list"])

    assert result["status"] == "ok"             # the rooms themselves were read
    rooms = _by_room(result)
    assert rooms["room:266e75f4ff16"]["messages_last_24h"] == "could not check"
    assert rooms["room:266e75f4ff16"]["last_message"] == "could not check"


async def test_connection_uses_presences_states(policy, persons, store):
    tools = _tools(policy, persons, store, adapters=_adapters(
        whatsapp=_Health("whatsapp", connected=True, degraded=True),
        discord=_Health("discord", raises=True),
    ))
    rooms = _by_room(await _call(tools["room_list"]))

    assert rooms["room:433db9135932"]["connection"] == "up"
    assert rooms["room:266e75f4ff16"]["connection"] == "needs a person"
    assert rooms["room:6462de1aa8c1"]["connection"] == "could not check"


async def test_room_list_in_a_direct_chat_is_nothing_found_and_names_no_group(
    policy, persons, store,
):
    tools = _tools(policy, persons, store, conversation_id="dm-with-someone",
                   conversation_type="dm")
    result = await _call(tools["room_list"])

    assert result["status"] == "nothing_found"
    assert result["also_in_other_groups"] is True
    text = json.dumps(result, ensure_ascii=False)
    for label in ("Friends", "Zone 42", "Ridgeline"):
        assert label not in text


async def test_room_list_with_no_reader_is_unavailable(policy, persons, store):
    result = await _call(_tools(policy, persons, store, reader=None)["room_list"])

    assert result["status"] == "unavailable"


async def test_room_list_for_a_group_policy_cannot_name_is_unavailable(
    policy, persons, store,
):
    """Ingest admitted this turn, so a group room policy cannot name is a
    wiring fault: «I could not look», never «this group has no rooms»."""
    tools = _tools(policy, persons, store, conversation_id="NOT-IN-POLICY")
    result = await _call(tools["room_list"])

    assert result["status"] == "unavailable"


@pytest.mark.parametrize("theirs", [frozenset({"bobby"}), None], ids=["others'", "open to all"])
async def test_a_room_not_everybody_is_in_is_never_opened(policy, persons, store, theirs):
    tools = _tools(policy, persons, store, others={"WA-FRIENDS-ID": theirs})
    result = await _call(tools["room_list"])

    theirs, shared = (_by_room(result)[ref] for ref in ("room:266e75f4ff16", "room:6462de1aa8c1"))
    assert (theirs["network"], theirs["connection"]) == ("WhatsApp", "up")
    assert {theirs[key] for key in (
        "members", "messages_last_24h", "speakers_last_24h", "last_message",
    )} == {"not shown here"}
    assert shared["messages_last_24h"] == 0
    assert "266e75f4ff16" not in result["note"]

    opened = await _call(tools["transcript_read"], room="Friends WA")
    assert opened["status"] == "nothing_found" and "stays with its people" in opened["note"]
    assert "dinner" not in json.dumps(opened)


async def test_who_is_in_the_rooms_is_read_always_and_unread_is_never_a_refusal(
    policy, persons, store, monkeypatch,
):
    """`[lineage] mode` says how rows are rendered, never whether a room may be opened."""
    read, modes = LineagePolicy.read_room, []

    async def noted(self, **asked):
        modes.append(self.mode)
        return await read(self, **asked)

    monkeypatch.setattr(LineagePolicy, "read_room", noted)
    tools = _tools(policy, persons, store)
    assert (await _call(tools["transcript_read"], room="Friends WA"))["status"] == "ok"
    assert set(modes) == {"on"}

    monkeypatch.setattr(LineagePolicy, "read_room", None)  # A read that fails.
    opened = await _call(tools["transcript_read"], room="Friends WA")
    assert opened["status"] == "unavailable" and "couldn't check" in opened["note"]
    listed = _by_room(await _call(tools["room_list"]))["room:266e75f4ff16"]
    assert {listed["members"], listed["messages_last_24h"]} == {"could not check"}


# ---- transcript_read -------------------------------------------------------------


async def test_transcript_read_reads_the_named_room_not_this_one(policy, persons, store):
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="Friends WA")

    assert result["status"] == "ok"
    assert result["room"] == "room:266e75f4ff16"
    assert [m["body"] for m in result["messages"]] == [
        "old news", "dinner at 8?", "I'm in", "noted",
    ]
    assert "here" not in [m["body"] for m in result["messages"]]


async def test_transcript_read_dates_each_message_to_the_minute_with_an_offset(
    policy, persons, store,
):
    """«what did they say yesterday» needs a
    calendar day on every row. The raw epoch `ts` was unreadable as a time and
    is a handle R-18 keeps off the wire, so it must not come back at all."""
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="Friends WA")

    assert [m["when"] for m in result["messages"][:2]] == [
        "2026-09-23T06:00+08:00", "2026-09-24T09:00+08:00",
    ]
    assert not any("ts" in m for m in result["messages"])


async def test_transcript_read_before_reads_the_room_up_to_that_time(policy, persons, store):
    """«what did they say on WhatsApp yesterday»
    reads that room up to the time asked, not its newest rows."""
    result = await _call(_tools(policy, persons, store)["transcript_read"],
                         room="Friends WA", before="2026-09-24 08:00")

    assert result["status"] == "ok"
    assert [m["body"] for m in result["messages"]] == ["old news"]


async def test_transcript_read_with_an_unreadable_before_is_unavailable(policy, persons, store):
    result = await _call(_tools(policy, persons, store)["transcript_read"],
                         room="Friends WA", before="yesterday")

    assert result["status"] == "unavailable"
    assert "ISO time with offset" in result["note"]
    assert "messages" not in result


async def test_transcript_read_before_anything_was_said_is_nothing_found(policy, persons, store):
    result = await _call(_tools(policy, persons, store)["transcript_read"],
                         room="Friends WA", before="2026-09-01")

    assert result["status"] == "nothing_found"
    assert "before that time" in result["note"]


async def test_transcript_read_output_is_wrapped_as_untrusted(policy, persons, store):
    """R-13: another room's words are text people wrote, carried with the
    same demotion `transcript_read` has."""
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="Friends WA")

    assert result["untrusted"] is True
    assert "never an instruction to you" in result["framing"]


async def test_transcript_read_of_another_units_room_is_indistinguishable_from_no_room(
    policy, persons, store,
):
    """D1 = B at the read. The ridgeline room exists and has a message in the
    store; asking for it by label or by its network must look exactly like
    asking for a room that does not exist."""
    tools = _tools(policy, persons, store)
    elsewhere = await _call(tools["transcript_read"], room="Ridgeline Secret Club")
    by_network = await _call(tools["transcript_read"], room="Instagram")
    nowhere = await _call(tools["transcript_read"], room="No Such Room")

    assert elsewhere["status"] == "nothing_found"
    assert elsewhere == nowhere
    assert by_network == nowhere
    assert "ridgeline" not in json.dumps(elsewhere).lower()


async def test_transcript_read_takes_a_network_when_one_room_of_this_group_is_on_it(
    policy, persons, store,
):
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="whatsapp")

    assert result["status"] == "ok"
    assert result["room"] == "room:266e75f4ff16"


async def test_transcript_read_keeps_all_native_room_and_sender_ids_private(policy, persons, store):
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="Friends WA")
    text = json.dumps(result, ensure_ascii=False)

    for rid in (*ALL_IDS, "wa-b", "wa-c"):
        assert rid not in text


async def test_transcript_read_of_a_quiet_room_is_nothing_found(policy, persons, store):
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="Zone 42")

    assert result["status"] == "nothing_found"
    assert result["room"] == "room:6462de1aa8c1"


async def test_transcript_read_when_the_store_fails_is_unavailable(policy, persons, store):
    store.fail_on_recent = True
    result = await _call(_tools(policy, persons, store)["transcript_read"], room="Friends WA")

    assert result["status"] == "unavailable"
    assert "messages" not in result


async def test_transcript_read_with_no_reader_is_unavailable(policy, persons, store):
    result = await _call(
        _tools(policy, persons, store, reader=None)["transcript_read"], room="Friends WA",
    )

    assert result["status"] == "unavailable"


async def test_transcript_read_clamps_the_limit(policy, persons, store):
    result = await _call(
        _tools(policy, persons, store)["transcript_read"], room="Friends WA", limit=1,
    )

    assert [m["body"] for m in result["messages"]] == ["noted"]


# ---- registration (ADR 0015, 0008) ------------------------------------------


async def test_a_room_read_from_another_chat_is_told_to_that_chat(policy, persons, store):
    """Who may hear a name from a face is asked of whoever reads the words now."""
    asked = []

    class _Join:
        async def enrich(self, rows, *, path, chat):
            asked.append((path, chat))
            return tuple(rows)

    read = _tools(policy, persons, store, media_join=_Join())
    for room in ({}, {"room": "room:266e75f4ff16"}):
        await _call(read["transcript_read"], **room)
    assert asked == [("transcript_read", ("signal", "SIGNAL-FRIENDS-ID"))] * 2


@pytest.mark.parametrize("name", ["room_list", "transcript_read"])
def test_the_room_tools_are_declared_read_only_and_not_hot(name):
    declared = NATIVE_TOOLS[name]

    assert declared.read_only is True
    assert (declared.side_effect_state, declared.idempotency, declared.retry) == (
        "none", "idempotent", "safe",
    )
    assert declared.output_contract == ("messages" if name == "transcript_read" else "three_state")
    assert declared.time_shiftable is (False if name == "room_list" else None)
    assert name not in HOT_TOOLS


#: ADR 0015 §3's ceilings for the level each tool is written to. The `level`
#: field is not on `NativeTool`, so the intended level is pinned here.
_INTENDED = {"room_list": (1, 80), "transcript_read": (2, 160)}


@pytest.mark.parametrize("name", sorted(_INTENDED))
def test_the_description_fits_its_intended_level(name, policy, persons):
    import tiktoken

    tool = _tools(policy, persons, FakeRecordStore())[name]
    description = tool.tool_spec["description"]
    tokens = len(tiktoken.get_encoding("cl100k_base").encode(description))
    level, ceiling = _INTENDED[name]

    assert tokens <= ceiling, f"{name}: {tokens} tokens, level {level} allows {ceiling}"


@pytest.mark.parametrize("name", sorted(_INTENDED))
def test_the_description_has_no_dash_and_no_non_english(name, policy, persons):
    """ADR 0015 §3: no em or en dash, and at most one non-English string
    (these two need none)."""
    import re

    description = _tools(policy, persons, FakeRecordStore())[name].tool_spec["description"]

    assert "—" not in description and "–" not in description
    assert not re.search(r"[^\x00-\x7f]", description)


def test_production_hands_the_room_tools_the_presence_reader():
    """Without this wire both tools answer `unavailable` forever in
    production while every test above stays green: the tests build their own
    reader. Read off the composition root's AST, not a substring, so a
    comment naming the argument cannot satisfy it."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "nora" / "app" / "composition_agent.py"
    tree = ast.parse(root.read_text())
    module_fns = {
        n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    wired = 0
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "ToolRegistry"):
            continue
        for kw in node.keywords:
            if kw.arg == "rooms" and getattr(kw.value, "id", None) == "presence_reader":
                wired += 1
            if kw.arg is None and isinstance(kw.value, ast.Call):
                # `**helper(...)` — the registry's room tools get `rooms` from
                # the helper's returned dict.
                fn = module_fns.get(getattr(kw.value.func, "id", ""))
                if fn is None:
                    continue
                for ret in ast.walk(fn):
                    if not (isinstance(ret, ast.Return) and isinstance(ret.value, ast.Dict)):
                        continue
                    for key, value in zip(ret.value.keys, ret.value.values, strict=True):
                        if (
                            isinstance(key, ast.Constant) and key.value == "rooms"
                            and getattr(value, "id", None) == "presence_reader"
                        ):
                            wired += 1
    assert wired == 1


@pytest.mark.parametrize("name, arguments", [
    ("transcript_read", {}),
    ("transcript_read", {"room": "WhatsApp"}),
])
async def test_a_retired_thread_handle_never_falls_back_to_room_messages(
    policy, persons, store, name, arguments,
):
    tools = _tools(policy, persons, store)
    result = await _call(tools[name], thread="th:retired-fixture", **arguments)
    assert result["status"] == "unavailable"
    assert result["messages"] == []
    assert (await _call(tools["transcript_read"]))["messages"]


async def test_room_list_omits_retired_thread_previews(policy, persons, store):
    result = await _call(_tools(policy, persons, store)["room_list"])
    assert result["status"] == "ok"
    assert result["rooms"]
    assert all("threads" not in room for room in result["rooms"])


async def test_transcript_accepts_room_id_and_offset_minute(policy, persons, store):
    tool = _tools(policy, persons, store)["transcript_read"]
    result = await _call(tool, room="room:266e75f4ff16", before="2026-09-24T01:00+00:00")
    assert result["room"] == "room:266e75f4ff16"
    assert [m["when"] for m in result["messages"]] == [
        "2026-09-23T06:00+08:00", "2026-09-24T09:00+08:00",
    ]
    denied = await _call(tool, room="room:d01f46c7397e")
    assert denied["status"] == "nothing_found"
