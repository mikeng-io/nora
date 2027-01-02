"""What a tool answers in chat is what Clearance opens there and nothing else, asked of the tools
themselves with the people of docs/design/principles.md: Anna, Ben and Carl in Friends, only Anna
and Ben in Games, and Dora, who is in none of the unit's rooms."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.subagent_desk import SubagentDesk
from nora.agent.tool_deps import (
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.conversation.adapters.tools import record, rooms
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.compute import ComputeJob, ComputeJobState
from nora.domain.identity import room_handle
from nora.domain.lineage import (
    PLAY,
    PORTAL,
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    LiveRoom,
    message,
)
from nora.domain.models import NormalizedMessage
from nora.domain.ports import MusicBridges
from nora.domain.social_stream import RecordedItem
from nora.domain.subagent import SUBAGENT_KIND
from nora.engagement.self_presence import PresenceReader
from nora.memory import before_the_model, looked_up
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.domain.retrieval import ReadingRoom
from nora.obs.metrics import Metrics
from nora.testing import FakeComputeJobStore, FakeRecordStore
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.unit.test_before_sending import (
    ANNA,
    BEN,
    CARL,
    DORA,
    FRIENDS,
    GAMES,
    PEOPLE,
    F,
    G,
    World,
    _pass,
)

NOW = datetime(2026, 1, 2, 4, tzinfo=UTC)
#: The columns of the example, by where the question is asked.
COLUMNS = (FRIENDS, GAMES, ANNA, CARL)
OF_THE_UNIT = {name: PEOPLE[name] for name in (FRIENDS, GAMES)}
#: A question about Anna's own things, by the tool that answers it.
QUESTIONS: dict[str, dict[str, Any]] = {
    "social_read": {"person": "Anna", "interval": "2026-01-01/2026-01-02"},
    "activity_read": {"names": ["Anna"]},
    "activity_query": {"names": ["Anna"], "at": "2026-01-02T10:00+08:00"},
}


class _Posts:
    """Each person posted one thing, in the one unit there is."""

    down = False

    async def items_of(self, *, unit: str, persons: Any, **_: Any) -> list[RecordedItem]:
        if self.down:
            raise OSError("down")
        assert unit == "unit"
        return [RecordedItem(
            network="instagram", kind="post", collab=False, taken_at=NOW - timedelta(hours=2),
            expires_at=None, caption=f"a post of {persons[0]}", location="the harbour")]


class _Activity:
    async def live(self, unit: str, people: Any, now: Any) -> list[dict[str, Any]]:
        return [{"person": name, "source": "generated", "visibility": "observed",
                 "activities": []} for name in people.values()]

    async def timeline(self, unit: str, people: Any, *_: Any, **__: Any) -> dict[str, Any]:
        return {"status": "ok", "timeline": [{"person": name} for name in people.values()]}


class Tools(World):
    """The tools as a turn in one place holds them, with who is there read anew at each call."""

    def __init__(self, people: Any = OF_THE_UNIT, links: Any = (), *, location: Any = ()) -> None:
        super().__init__(people, links)
        self.records: Any = FakeRecordStore()
        self.posts = _Posts()
        self.jobs = FakeComputeJobStore()
        self.graph: Any = None
        self.live: Any = None
        self.worker: Any = None
        self.media = MediaDeps()
        self.profiles: Any = None
        self.location = frozenset(location)
        self.whereabouts = LocationDeps()
        self.music = MusicBridges()
        #: Who asks in a group; in a private chat it is whose chat it is.
        self.asks: str | None = None
        self.platform, self.unit = "signal", "unit"

    def lineage(self) -> LineagePolicy:
        policy = LineagePolicy.from_policy(self.policy, access=self.access)
        rooms = tuple(replace(room, location=room.primary_id in self.location)
                      for room in policy.rooms)
        return replace(policy, circles=(frozenset({ANNA, BEN}),), rooms=rooms,
                       _by_id={(room.platform, room.primary_id): room for room in rooms})

    def at(self, place: str) -> dict[str, Any]:
        private = place not in PEOPLE
        room = Room(platform=PORTAL if private else self.platform, conversation_id=place,
                    access=self.access, tagger=self.persons.by_person.get(self.asks or place),
                    roster_source=None if private else self.roster)
        reader = PresenceReader(policy=self.policy, adapters={}, rosters=self.rosters)
        reader.activity = _Activity()
        desk = SubagentDesk(jobs=self.jobs, clock=lambda: NOW)
        if self.worker is not None:
            desk.attach(self.worker)
        return {spec.name: spec.call for spec in build_tool_specs(deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=self.records, conversation_id=place,
                conversation_type="dm" if private else "group", persons=self.persons,
                deliverer=SinkSender(), metrics=Metrics(), room=room),
            collaborators=ToolCollaborators(
                memory=MemoryDeps(lineage=self.lineage(), graph_retrieval=self.graph,
                                  profile_reader=self.profiles),
                media=self.media,
                conversation=ConversationDeps(rooms=reader, music=self.music),
                location=self.whereabouts,
                social_web=SocialWebDeps(social_items=self.posts, social_source=self.live),
                runtime=RuntimeDeps(
                    clock=lambda: NOW, subagent=desk, unit_for=lambda *_: self.unit)),
        ))}

    async def ask(self, place: str, tool: str, **asked: Any) -> dict[str, Any]:
        answer: dict[str, Any] = await self.at(place)[tool](**asked)
        return answer

    async def answers(self, tool: str) -> dict[str, str]:
        return {place: (await self.ask(place, tool, **QUESTIONS[tool]))["status"]
                for place in COLUMNS}

    async def said(self, room: str, body: str) -> int:
        return await self.records.append(message=NormalizedMessage(
            "signal", room, "group", ANNA, "Anna",
            int((NOW - timedelta(hours=1)).timestamp() * 1000), body, {}))


# ---- a post and play are the unit's ---------------------------------------------------------


@pytest.mark.parametrize("tool", QUESTIONS)
async def test_a_post_or_play_is_open_to_the_unit_and_closed_only_where_a_guest_is(tool) -> None:
    world, everywhere = Tools(), dict.fromkeys(COLUMNS, "ok")
    assert await world.answers(tool) == everywhere
    world.joins(DORA, FRIENDS)
    assert await world.answers(tool) == {**everywhere, FRIENDS: "nothing_found"}
    world.leaves(DORA, FRIENDS)
    world.joins("an account of nobody", FRIENDS)
    assert await world.answers(tool) == {**everywhere, FRIENDS: "nothing_found"}
    world.leaves("an account of nobody", FRIENDS)
    assert await world.answers(tool) == everywhere


@pytest.mark.parametrize("tool", QUESTIONS)
async def test_whose_it_is_need_not_be_there(tool) -> None:
    world, asked = Tools(), dict(QUESTIONS[tool])
    asked.update({"person": "Carl"} if "person" in asked else {"names": ["Carl"]})
    answer = await world.ask(GAMES, tool, **asked)
    assert answer["status"] == "ok" and CARL in str(answer).lower()


@pytest.mark.parametrize("tool", QUESTIONS)
async def test_what_is_closed_reads_as_a_name_nobody_has(tool) -> None:
    world, asked = Tools(), dict(QUESTIONS[tool])
    nobody = {**asked, **({"person": "Zed"} if "person" in asked else {"names": ["Zed"]})}
    dora = {**asked, **({"person": "Dora"} if "person" in asked else {"names": ["Dora"]})}
    unknown = await world.ask(GAMES, tool, **nobody)
    assert unknown["status"] == "nothing_found"
    assert await world.ask(GAMES, tool, **dora) == unknown, "she is in no room of the unit"
    world.joins(DORA, GAMES)
    assert await world.ask(GAMES, tool, **asked) == unknown


@pytest.mark.parametrize("tool", QUESTIONS)
async def test_a_list_that_was_not_read_is_never_nothing(tool) -> None:
    world = Tools()
    world.roster.fail = True
    assert (await world.answers(tool)) == {
        FRIENDS: "unavailable", GAMES: "unavailable", ANNA: "ok", CARL: "ok"}


async def test_play_asked_about_nobody_by_name_is_of_everybody_who_may_be_told_of() -> None:
    world = Tools()
    told = {place: {row["person"] for row in (await world.ask(place, "activity_read"))["people"]}
            for place in COLUMNS}
    assert told == {place: {"Anna", "Ben", "Carl"} for place in COLUMNS}


async def test_ones_own_play_is_always_ones_own() -> None:
    world = Tools({**OF_THE_UNIT, FRIENDS: {BEN, CARL}, GAMES: {BEN}})
    assert (await world.ask(ANNA, "activity_read", names=["Anna"]))["status"] == "ok"
    assert (await world.ask(ANNA, "activity_read", names=["Ben"]))["status"] == "nothing_found"


async def test_where_a_post_was_made_is_told_where_its_author_tells_where_they_are() -> None:
    world = Tools(location={FRIENDS})
    told = {place: "harbour" in str(await world.ask(place, "social_read", **QUESTIONS[
        "social_read"])) for place in COLUMNS}
    assert told == {FRIENDS: True, GAMES: False, ANNA: True, CARL: True}


async def test_a_post_store_that_is_down_is_unavailable() -> None:
    world = Tools()
    world.posts.down = True
    assert set((await world.answers("social_read")).values()) == {"unavailable"}


# ---- another room's messages ----------------------------------------------------------------


async def test_another_rooms_messages_open_where_everybody_was_there() -> None:
    world = Tools()
    await world.said(FRIENDS, "in Friends")
    await world.said(GAMES, "in Games")

    async def reads(place: str, room: str) -> str:
        answer = await world.ask(place, "transcript_read", room=room_handle(room))
        assert (answer["status"] == "ok") is (f"in {room[7:].title()}" in str(answer))
        return answer["status"]

    assert await reads(GAMES, F) == "ok"
    assert await reads(FRIENDS, G) == "nothing_found"
    assert (await reads(ANNA, F), await reads(ANNA, G)) == ("ok", "ok")
    assert (await reads(CARL, F), await reads(CARL, G)) == ("ok", "nothing_found")
    world.joins(DORA, GAMES)
    assert await reads(GAMES, F) == "nothing_found"
    world.leaves(DORA, GAMES)
    assert await reads(GAMES, F) == "ok"
    world.roster.fail = True
    assert await reads(GAMES, F) == "unavailable"
    assert await reads(ANNA, F) == "ok"


async def test_a_room_that_is_closed_reads_as_one_that_is_not_there() -> None:
    world = Tools()
    await world.said(GAMES, "in Games")
    for place in (FRIENDS, CARL):
        nowhere = await world.ask(place, "transcript_read", room="nowhere")
        assert nowhere["status"] == "nothing_found"
        assert await world.ask(place, "transcript_read", room=GAMES) == nowhere


async def test_the_busiest_room_is_said_to_be_so_only_of_those_that_are_open() -> None:
    world, uncounted = Tools(), "A room listed without its activity is not counted"
    assert uncounted in (await world.ask(FRIENDS, "room_list"))["note"]
    assert uncounted not in (await world.ask(GAMES, "room_list"))["note"]


async def test_a_line_about_somebody_from_before_they_joined_is_closed_to_them(
    monkeypatch,
) -> None:
    world = Tools()
    line = await world.said(FRIENDS, "Carl is moving")
    await world.said(FRIENDS, "see you there")
    link = AcquaintanceLink("known-before", frozenset({CARL}), messages=frozenset({line}))
    told = Tools(links=(link,))
    told.records = world.records
    read = await told.ask(CARL, "transcript_read", room=FRIENDS)
    assert "see you there" in str(read) and "moving" not in str(read)
    assert "moving" in str(await told.ask(ANNA, "transcript_read", room=FRIENDS))
    # Each line found is asked about again, so a search that let it through reads nothing.
    window = rooms._read_window
    monkeypatch.setattr(rooms, "_read_window", lambda *a, **asked: window(
        *a, **{**asked, "closed": frozenset()}))
    monkeypatch.setattr(record, "_read_window", rooms._read_window)
    for place, asked in ((CARL, {"room": FRIENDS}), (FRIENDS, {"room": FRIENDS}), (FRIENDS, {})):
        read = await told.ask(place, "transcript_read", **asked)
        assert read["status"] == "unavailable" and "moving" not in str(read), (place, asked)


# ---- which rooms are named ------------------------------------------------------------------


async def test_a_web_chat_is_told_of_the_rooms_that_are_open_in_it() -> None:
    world = Tools()
    listed = {place: {row["room"]: row for row in (await world.ask(place, "room_list"))["rooms"]}
              for place in COLUMNS}
    assert {place: set(rows) for place, rows in listed.items()} == {
        FRIENDS: {room_handle(F), room_handle(G)}, GAMES: {room_handle(F), room_handle(G)},
        ANNA: {room_handle(F), room_handle(G)}, CARL: {room_handle(F)}}
    assert "members" not in listed[FRIENDS][room_handle(G)], "nothing is told of a closed room"
    assert listed[GAMES][room_handle(F)]["members"] == 3


@pytest.mark.parametrize("place", COLUMNS)
async def test_a_room_is_told_of_where_a_search_opens_its_words(place) -> None:
    world = Tools()
    rows = (await world.ask(place, "room_list"))["rooms"]
    reading = ReadingRoom(PORTAL if place not in PEOPLE else "signal", place,
                          LiveRoom(frozenset(PEOPLE.get(place, {place}))))
    _, scope, _ = await RetrievalAccess(world.access, world.lineage()).authority(
        reading, frozenset(), None)
    assert {row["room"] for row in rows if "members" in row} == {
        room_handle(room) for room in (F, G) if room in (scope.search_rooms or ())}


async def test_a_web_chat_of_somebody_in_no_room_is_told_of_none() -> None:
    world = Tools({FRIENDS: {ANNA, BEN}, GAMES: {ANNA, BEN}})
    answer = await world.ask(CARL, "room_list")
    assert answer["status"] == "nothing_found" and "rooms" not in answer


# ---- a job and its report -------------------------------------------------------------------


def _job(room: str, *made_from: Lineage, name: str = "a job", **kept: Any) -> ComputeJob:
    """A finished job of `room`, with what its pass had looked into and what its worker had."""
    launched, *worked = made_from or (None,)
    at = kept.pop("at", NOW)
    return ComputeJob(**{
        "id": uuid4(), "backend_job_id": f"b-{uuid4().hex}", "task": name, "artifact_id": None,
        "platform": "signal", "conversation_id": room, "conversation_type": "group",
        "requester_person_id": ANNA, "created_at": at, "state": ComputeJobState.DONE,
        "completed_at": at, "result_url": None, "result_summary": None, "error": None,
        "task_sha256": "0" * 64, "context_sha256": "0" * 64, "kind": SUBAGENT_KIND,
        "payload": {"title": name, "sources": launched.to_json() if launched else None},
        "result_report": f"the report of {name}",
        "checkpoint": {"sources": worked[0].to_json()} if worked else None, **kept})


def _of(*entries: LineageEntry) -> Lineage:
    return Lineage.of({ROW: entries})


async def _jobs_open(job: ComputeJob, world: Tools | None = None) -> dict[str, str]:
    """What each place answers about one job, listed and read, which has to be the same."""
    world = world or Tools()
    await world.jobs.create(job)
    found = {}
    for place in COLUMNS:
        read = await world.ask(place, "subagent_read", id=str(job.id))
        listed = await world.ask(place, "subagent_list")
        assert (read["status"], "the report" in str(read)) == (
            listed["status"], "the report" in str(listed))
        found[place] = read["status"]
    return found


NOTHING, OPEN = "nothing_found", "ok"


@pytest.mark.parametrize(("job", "shown"), [
    (_job(GAMES, _of(message(G)), _of(message(G))),
     {FRIENDS: NOTHING, GAMES: OPEN, ANNA: OPEN, CARL: NOTHING}),
    (_job(FRIENDS, _of(message(F)), _of(message(F))), dict.fromkeys(COLUMNS, OPEN)),
    (_job(FRIENDS, _of(message(F)), _of(message(F), message(G))),
     {FRIENDS: NOTHING, GAMES: OPEN, ANNA: OPEN, CARL: NOTHING}),
    (_job(FRIENDS, _of(message(F)), _of(message(F), message(f"{PORTAL}:{ANNA}"))),
     {FRIENDS: NOTHING, GAMES: NOTHING, ANNA: OPEN, CARL: NOTHING}),
    # A report that does not say what it was made from stays in its room.
    (_job(GAMES), {FRIENDS: NOTHING, GAMES: OPEN, ANNA: NOTHING, CARL: NOTHING}),
    (_job(GAMES, _of(message(G))),
     {FRIENDS: NOTHING, GAMES: OPEN, ANNA: NOTHING, CARL: NOTHING}),
], ids=["of Games", "of Friends", "of both", "of a private chat", "of nothing it says",
        "of nothing its worker says"])
async def test_a_job_is_open_where_all_it_was_made_from_is(job, shown) -> None:
    assert await _jobs_open(job) == shown


async def test_a_job_made_from_play_is_closed_in_its_own_room_while_a_guest_is_there() -> None:
    world, played = Tools(), _of(message(G), LineageEntry(PLAY, BEN))
    job = _job(GAMES, played, played)
    world.joins(DORA, GAMES)
    assert await _jobs_open(job, world) == {
        FRIENDS: NOTHING, GAMES: NOTHING, ANNA: OPEN, CARL: NOTHING}
    world.leaves(DORA, GAMES)
    assert (await world.ask(GAMES, "subagent_read", id=str(job.id)))["status"] == OPEN
    world.roster.fail = True
    assert (await world.ask(GAMES, "subagent_read", id=str(job.id)))["status"] == "unavailable"
    assert (await world.ask(GAMES, "subagent_list"))["status"] == "unavailable"


async def test_jobs_that_are_closed_push_out_none_that_is_open() -> None:
    world = Tools()
    old = _job(FRIENDS, _of(message(F)), _of(message(F)), name="old", at=NOW - timedelta(days=1))
    await world.jobs.create(old)
    for _ in range(120):
        await world.jobs.create(_job(FRIENDS, _of(message(F)), _of(message(G))))
    listed = await world.ask(FRIENDS, "subagent_list")
    assert [job["title"] for job in listed["jobs"]] == ["old"]


async def test_the_list_of_jobs_says_which_it_leaves_out() -> None:
    world, its = Tools(), _of(message(F))
    for days in (29, 31):
        await world.jobs.create(_job(FRIENDS, its, its, at=NOW - timedelta(days=days),
                                     name=str(days)))
    listed = await world.ask(FRIENDS, "subagent_list")
    assert [job["title"] for job in listed["jobs"]] == ["29"]
    assert "ended in the last 30 days" in listed["note"] and "There are more" not in listed["note"]
    for _ in range(10):
        await world.jobs.create(_job(FRIENDS, its, its))
    # One that is closed here is not hinted at.
    await world.jobs.create(_job(FRIENDS, its, _of(message(G)), name="closed"))
    listed = await world.ask(FRIENDS, "subagent_list")
    assert len(listed["jobs"]) == 10 and "There are more; only the newest 10" in listed["note"]
    none = await Tools().ask(FRIENDS, "subagent_list")
    assert none["status"] == "nothing_found" and "ended in the last 30 days" in none["note"]


async def test_a_job_is_stopped_only_from_the_room_it_was_asked_for_in() -> None:
    world, its = Tools(), _of(message(G))
    job = _job(GAMES, its, its)
    await world.jobs.create(job)
    unknown = await world.ask(ANNA, "subagent_cancel", id=str(uuid4()))
    assert await world.ask(ANNA, "subagent_cancel", id=str(job.id)) == unknown
    assert (await world.ask(GAMES, "subagent_cancel", id=str(job.id)))[
        "status"] == "already_present"


# ---- what an answer says it is from ---------------------------------------------------------


async def _brought(world: Tools, place: str, tool: str, **asked: Any) -> tuple[set[Any], bool]:
    """What one answer was made from beside its own room, and whether some of it is not known."""
    with _pass(f"signal:{place}"):
        answer = await world.ask(place, tool, **asked)
        assert answer.get("status", "ok") == "ok", answer
        seen, found = before_the_model(), looked_up()
        assert seen is not None and found is not None
        return set(found.entries()), seen.untold


@pytest.mark.parametrize(("tool", "asked", "sources"), [
    ("activity_read", {"names": ["Carl"]}, {LineageEntry(PLAY, CARL)}),
    ("activity_query", {**QUESTIONS["activity_query"], "names": ["Carl"]},
     {LineageEntry(PLAY, CARL)}),
    ("social_read", {**QUESTIONS["social_read"], "person": "Carl"}, {LineageEntry(SOCIAL, CARL)}),
    ("member_search", {"name": "Anna"}, set()),
    ("member_list", {}, set()),
    ("transcript_read", {}, set()),
    ("transcript_read", {"room": FRIENDS}, {message(F)}),
    ("subagent_list", {}, {message(F), LineageEntry(PLAY, BEN)}),
])
async def test_an_answer_says_what_it_is_from(tool, asked, sources) -> None:
    world = Tools()
    await world.said(FRIENDS, "in Friends")
    made_from = _of(message(F), LineageEntry(PLAY, BEN))
    await world.jobs.create(_job(GAMES, made_from, made_from))
    assert await _brought(world, GAMES, tool, **asked) == (sources, False)


async def test_a_place_in_a_post_says_whose_whereabouts_it_tells() -> None:
    world = Tools(location={GAMES})
    entries, _ = await _brought(world, GAMES, "social_read", **QUESTIONS["social_read"])
    assert entries == {LineageEntry(SOCIAL, ANNA), LineageEntry(PRESENCE, ANNA)}


@pytest.mark.parametrize(("tool", "asked", "with_a_guest"), [
    ("activity_read", {"names": ["Anna"]}, "closed"),
    ("member_search", {"name": "Anna"}, "open"),
    ("math_run", {"expression": "1+1"}, "open"),
])
async def test_what_was_looked_up_goes_only_where_everybody_may_know_it(
    tool, asked, with_a_guest,
) -> None:
    """The question a relay asks of the room it goes to."""
    world = Tools()

    async def goes() -> str:
        with _pass():
            await world.ask(GAMES, tool, **asked)
            found = looked_up({G})
            assert isinstance(found, Lineage)
            return str(await world.sending.there("signal", FRIENDS, found))

    assert await goes() == "open"
    world.joins(DORA, FRIENDS)
    assert await goes() == with_a_guest
