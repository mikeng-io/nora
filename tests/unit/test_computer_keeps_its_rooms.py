"""Work on a computer that rooms share is told, resumed and stopped only where Clearance opens the
room it is from. The people are those of `docs/design/principles.md`; the tools, the block and the
browser's tabs are the real ones over in-memory stores."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ComputerDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.app.computer_delivery import deliver_computer_task
from nora.app.computer_dispatch import ComputerToolDispatch
from nora.app.computer_queue import ComputerAdmission
from nora.app.computer_sweeper import ComputerSessionSweeper, SweepRules
from nora.domain.compute import job_sources
from nora.domain.computer import BrowseOutcome, computer_dm_scope, computer_unit_scope
from nora.domain.computer_context import ComputerContextCaps, ComputerView
from nora.domain.computer_leases import ComputerLeases
from nora.domain.computer_rooms import work_rooms
from nora.domain.lineage import PORTAL, ROW, Lineage, RenderRoom, RoomFacts, message
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.engagement.computer_context import ComputerContextReader
from nora.engagement.context import TranscriptInjection
from nora.infra.computer.manager import MAX_PAGE_TARGETS, TabUnavailable
from nora.language.computer_render import render_computer
from nora.memory import gathering, looked_into, note_looked_up
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import (
    FakeBlobStore,
    FakeBrowserRunner,
    FakeComputeJobStore,
    FakeComputerEventStore,
    FakeComputerSessionStore,
    FakeComputerTaskStore,
    FakeRecordStore,
    FakeRosterSource,
    FakeSandboxRuntime,
)
from tests.builders import HONG_KONG
from tests.unit.test_scoped_computer import _register, _wired

ANNA, BEN, CARL = "anna", "ben", "carl"
FRIENDS, GAMES = "friends", "games"
UNIT = "unit"
SCOPE = computer_unit_scope(UNIT)
OWN = computer_dm_scope("anna-in-unit")
PEOPLE = {FRIENDS: {ANNA, BEN, CARL}, GAMES: {ANNA, BEN}}
NOW = datetime(2026, 2, 1, 12, tzinfo=UTC)
#: What the block says where not every list could be read.
MORE = "not everything could be looked at: there may be more than this"
NOBODY_COULD_TELL: frozenset[str] = frozenset({"unasked"})


@dataclass(frozen=True)
class Outage(LineagePolicy):
    """The lists of people as they are read while some of them cannot be."""

    fault: str = ""

    async def read_room(self, **asked: Any) -> RenderRoom:
        target = await super().read_room(**asked)
        if self.fault == "circles":
            return replace(target, circles_unread=True)
        if not self.fault:
            return target

        def cut(room: RoomFacts) -> RoomFacts:
            return replace(room, persons=None) if room.primary_id == self.fault else room

        return replace(target, room=cut(target.room), rooms=tuple(map(cut, target.rooms)),
                       unknown_members=True)


class HostOfTheVm:
    """The host's own say on a computer: what it was asked, by operation."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def request(self, operation: str, _scope: str, _key: str) -> dict[str, Any]:
        self.asked.append(operation)
        return {"status": "ok", "idle_eligible": True}


class Browser(FakeBrowserRunner):
    """A page opened and left open, as a browse task does it."""

    def __init__(self, manager: Any) -> None:
        super().__init__()
        self.manager = manager

    async def browse(self, *, scope, objective, start_url=None, task_id=None, record=None):
        owner = task_id or uuid.uuid4()
        try:
            async with self.manager.acquire(
                    scope, owner, must_exist=task_id is not None) as bound:
                bound.page.cdp.targets[bound.page.target_id]["url"] = (
                    start_url or "https://b.example")
                return BrowseOutcome("ok", answer="seen", url=start_url or "",
                                     task_id=str(owner), tab=bound.page.target_id)
        except TabUnavailable as refused:
            return BrowseOutcome("unavailable", reason=refused.reason)


class World:
    """One unit whose computer Friends and Games share."""

    def __init__(self, monkeypatch) -> None:
        self.people: dict[str, set[str]] = {room: set(who) for room, who in PEOPLE.items()}
        self.at = NOW
        self.fault = ""
        self.own_chat = False
        self.host = HostOfTheVm()
        self.runtime = FakeSandboxRuntime(clock=lambda: self.at)
        self.tasks = FakeComputerTaskStore()
        self.sessions = FakeComputerSessionStore(tasks=self.tasks)
        self.events = FakeComputerEventStore(sessions=self.sessions)
        self.admission = ComputerAdmission(
            tasks=self.tasks, clock=lambda: self.at,
            reconcile=lambda scope: asyncio.sleep(0, "quiet"))
        self.rig = _wired(monkeypatch, tasks=self.tasks, segments=self.admission,
                          lifecycle=self.host)
        _register(self.rig.runtime, scope=SCOPE)
        self.persons = Persons(
            {who: PersonRef(who, who.title()) for who in (ANNA, BEN, CARL)},
            {("signal", who): who for who in (ANNA, BEN, CARL)})
        self.reader = ComputerContextReader(
            sessions=self.sessions, events=self.events, runtime=self.runtime,
            caps=ComputerContextCaps(max_tokens=100_000), clock=lambda: self.at,
            metrics=Metrics(), scope_for=self.scope_for, room_tasks=self.tasks, tasks=self.tasks,
            tabs=self.rig.tabs)

    def scope_for(self, platform, conversation_id, conversation_type, **_: Any) -> str:
        return SCOPE if platform != PORTAL else OWN if self.own_chat else ""

    def lineage(self, policy: Policy, access: IdentityAccess) -> LineagePolicy:
        return replace(Outage.from_policy(policy, access=access), fault=self.fault)

    def policy(self) -> Policy:
        rooms = tuple(Conversation("signal", frozenset({key}), frozenset(who), primary_id=key,
                                   unit=UNIT) for key, who in self.people.items())
        return Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms}, _primary=UNIT)

    def rosters(self, there: Iterable[str] | None) -> dict[str, FakeRosterSource]:
        return {"signal": FakeRosterSource(
            groups={key: tuple(frozenset({p}) for p in (who if there is None else there))
                    for key, who in self.people.items()},
            fail=there is NOBODY_COULD_TELL)}

    def tools(self, key: str, asks: str = "work", *, there: Iterable[str] | None = None,
              dream: str = "") -> dict[str, Any]:
        platform = PORTAL if key == ANNA else "signal"
        policy = self.policy()
        access = IdentityAccess.for_files(self.persons, policy)
        room = Room(platform=platform, conversation_id=key, persons=self.persons, access=access,
                    roster_source=self.rosters(there).get(platform), self_ids=frozenset(),
                    tagger=self.persons.by_person[ANNA])
        specs = build_tool_specs(deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=None, conversation_id=key, persons=self.persons, deliverer=None,
                conversation_type="dm" if platform == PORTAL else "group",
                metrics=Metrics(), room=room, question=asks, dream_adaptor=dream),
            collaborators=self.collaborators(policy, access)))
        return {s.name: s.call for s in specs}

    def collaborators(self, policy: Policy, access: IdentityAccess) -> ToolCollaborators:
        return ToolCollaborators(
            media=MediaDeps(blob_store=FakeBlobStore()),
            memory=MemoryDeps(lineage=self.lineage(policy, access)),
            computer=ComputerDeps(
                computer=self.runtime, computer_events=self.events,
                computer_sessions=self.sessions, browser=Browser(self.rig.manager),
                browser_manager=self.rig.manager, computer_admission=self.admission,
                computer_scope_for=self.scope_for),
            runtime=RuntimeDeps(unit_for=lambda *_: UNIT, clock=lambda: self.at))

    async def run_queued(self, task: Any) -> Any:
        """A queued task's turn, asked anew with the rooms as they are when it comes."""
        policy = self.policy()
        access = IdentityAccess.for_files(self.persons, policy)
        dispatch = ComputerToolDispatch(
            registry=ToolRegistry(zone=HONG_KONG, collaborators=self.collaborators(policy, access)),
            store=None, persons=self.persons, metrics=Metrics(),
            rosters=self.rosters(None), policy=policy,
            scope_for=self.scope_for, access=access)
        claimed = await self.tasks.try_claim_head(task.id, now=self.at)
        return await self.admission.run_segment(claimed, dispatch(claimed))

    async def block(self, key: str, *, there: Iterable[str] | None = None) -> str:
        """The computer block as the turn of a message in `key` carries it."""
        block = render_computer(await self.view(key, there=there))
        return "" if block is None else block.body.text

    async def view(self, key: str, *, there: Iterable[str] | None = None) -> ComputerView | None:
        platform, policy = PORTAL if key == ANNA else "signal", self.policy()
        access = IdentityAccess.for_files(self.persons, policy)
        injection = TranscriptInjection(
            record_store=FakeRecordStore(), persons=self.persons, context_window=5,
            metrics=Metrics(), policy=policy, access=access, computer=self.reader,
            lineage=self.lineage(policy, access), rosters=self.rosters(there), zone=HONG_KONG)
        got = await injection.assemble(request=EngagementRequest(
            message=NormalizedMessage(
                platform=platform, conversation_id=key, sender_id=ANNA, sender_name="Anna",
                conversation_type="dm" if platform == PORTAL else "group", timestamp=1,
                body="hi", raw={}),
            decision=EngageDecision(True, "test"), tag_id="t"))
        return got.computer

    async def listed(self, key: str, **who: Any) -> list[str] | str:
        got = await self.tools(key, **who)["computer_session_list"]()
        return [s["objective"] for s in got["sessions"]] if got["status"] == "ok" else got["status"]


@pytest.fixture
def world(monkeypatch) -> World:
    return World(monkeypatch)


async def _work_in_games(world: World) -> str:
    """A session with a command, a job, a file and a browser tab; the tab's task id."""
    tools = world.tools(GAMES, "work out the scores")
    await tools["computer_write"](path="scores.csv", content="1,2")
    await tools["computer_run"](command="python scores.py")
    world.runtime.start_tmux(SCOPE, "scoring", running=True)
    world.runtime.start_process(SCOPE, "python scores.py --watch", pid=7, started=world.at)
    page = await tools["web_browse"](objective="scores", start_url="https://scores.example")
    assert page["status"] == "ok"
    return page["task"]


async def test_work_of_games_is_told_in_games_and_to_anna_alone_and_not_in_friends(world):
    tab = await _work_in_games(world)
    for key in (GAMES, ANNA):
        assert await world.listed(key) == ["work out the scores"], key
        block = await world.block(key)
        for told in ("work out the scores", "ran `python scores.py`", tab, "scores.example"):
            assert told in block, (key, told)
    assert await world.listed(FRIENDS) == "nothing_found"
    assert await world.block(FRIENDS) == ""


async def test_work_of_friends_is_told_in_games_whose_people_are_all_there(world):
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    assert await world.listed(FRIENDS) == await world.listed(GAMES) == ["plan the trip"]
    assert "ran `ls trip`" in await world.block(GAMES)


async def test_a_turn_that_is_told_of_work_keeps_the_room_it_was_done_for(world):
    tab = await _work_in_games(world)
    world.people["pair"] = {ANNA, BEN}
    games = message(f"signal:{GAMES}")
    assert (await world.view("pair")).rooms == {f"signal:{GAMES}"}
    for look in (lambda: world.listed("pair"),
                 lambda: world.tools("pair")["web_browse"](objective="go on", task=tab)):
        with gathering("signal:pair"):
            await look()
            assert games in set(looked_into().entries())
    with gathering(f"signal:{FRIENDS}"):
        assert await world.listed(FRIENDS) == "nothing_found"
        assert games not in set(looked_into().entries()), "nor does it say that there is some"


async def test_who_leaves_a_room_is_told_no_more_of_its_work_and_who_joins_is(world):
    await _work_in_games(world)
    world.people["pair"] = {BEN}
    assert await world.listed("pair") == ["work out the scores"]
    world.people[GAMES] = {ANNA}
    assert await world.listed("pair") == "nothing_found" and await world.block("pair") == ""
    assert await world.listed(GAMES) == ["work out the scores"]
    world.people[GAMES] = {ANNA, BEN, CARL}
    assert await world.listed(FRIENDS) == ["work out the scores"]


async def test_nothing_of_closed_work_shows_through_beside_a_rooms_own(world):
    tab = await _work_in_games(world)
    world.at += timedelta(hours=1)
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    beside = await world.block(FRIENDS)
    for closed in ("scor", tab, "tmux", "process", "file "):
        assert closed not in beside.replace("jobs and files are not listed", ""), closed
    assert await world.listed(FRIENDS) == ["plan the trip"]
    [session] = (await world.tools(FRIENDS)["computer_session_list"]())["sessions"]
    assert "1 run, last exit 0" in session["progress"] and "scor" not in str(session)
    assert await world.listed(GAMES) == ["plan the trip", "work out the scores"]


async def test_a_block_reads_the_same_whether_closed_work_is_there_or_not(monkeypatch):
    blocks = []
    for busy in (False, True):
        world = World(monkeypatch)
        if busy:
            await _work_in_games(world)
        world.at += timedelta(hours=2)
        await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
        world.at += timedelta(hours=1)
        if busy:
            await world.block(GAMES)
        view = await world.view(FRIENDS)
        blocks.append((render_computer(view).body.text, view.revision,
                       await world.tools(FRIENDS)["computer_session_list"]()))
    assert blocks[0] == blocks[1]
    assert "running unknown" in blocks[0][0], "what runs may be another room's, so it is not said"


async def test_jobs_and_files_are_told_where_every_room_of_the_computer_is_open(world):
    world.people[FRIENDS] = {ANNA, BEN}
    await _work_in_games(world)
    block = await world.block(FRIENDS)
    assert 'tmux "scoring"' in block and "process 7" in block and "file scores.csv" in block
    # A room that has left the unit used this computer too, and its files carry no room.
    del world.people[GAMES]
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    left = await world.block(FRIENDS)
    assert "ran `ls trip`" in left and "scor" not in left


async def test_a_task_of_a_closed_room_reads_like_one_that_never_was(world):
    tab = await _work_in_games(world)
    waiting = await world.admission.submit(
        scope=SCOPE, kind="native", payload={}, origin={
            "platform": "signal", "conversation_id": GAMES, "actor": "tag"})
    await world.admission.run_segment(waiting.task, asyncio.sleep(0, {"status": "ok"}))
    friends, never = world.tools(FRIENDS), str(uuid.uuid4())
    for closed in (tab, str(waiting.task.id)):
        assert await friends["computer_cancel"](task=closed) == await friends["computer_cancel"](
            task=never)
    for call in (friends["computer_capture"],
                 lambda task: friends["web_browse"](objective="go on", task=task)):
        assert await call(task=tab) == await call(task=never)
    assert [t.status for t in world.rig.tabs.rows.values()] == ["open"]
    assert (await world.tools(GAMES)["computer_capture"](task=tab))["status"] == "ok"


async def test_a_task_that_names_a_closed_rooms_tab_never_closes_it(world):
    tab = await _work_in_games(world)
    running = await world.admission.submit(scope=SCOPE, kind="native", payload={}, origin={})
    asked = await world.admission.submit(
        scope=SCOPE, kind="browse", payload={"args": {"task": tab}}, origin={
            "platform": "signal", "conversation_id": FRIENDS, "actor": "tag"})
    await world.admission.run_segment(running.task, asyncio.sleep(0, {"status": "ok"}))
    got = await world.tools(FRIENDS)["computer_cancel"](task=str(asked.task.id))
    assert got["status"] == "ok"
    assert [t.status for t in world.rig.tabs.rows.values()] == ["open"]


async def test_a_page_that_another_room_went_on_with_is_from_both(world):
    tab = await _work_in_games(world)
    world.people["pair"] = {ANNA, BEN}
    world.people[GAMES] = {ANNA, BEN, CARL}
    got = await world.tools("pair")["web_browse"](objective="go on", task=tab)
    assert got["status"] == "ok"
    assert tab in await world.block("pair")
    assert tab not in await world.block(GAMES), "Carl is not in the room that used it last"


async def test_a_popup_is_from_the_rooms_of_the_page_that_opened_it(world):
    tab = await _work_in_games(world)
    [page] = world.rig.tabs.rows.values()
    world.rig.cdp.targets["popup"] = {
        "url": "https://scores.example/more", "title": "", "openerId": page.target_id}
    await world.tools(GAMES)["web_browse"](objective="go on", task=tab)
    popup = next(t for t in world.rig.tabs.rows.values() if t.via == "popup")
    assert str(popup.task_id) == tab and popup.rooms == (f"signal:{GAMES}",)


async def test_the_places_own_work_is_told_when_nobody_can_tell_who_is_there(world):
    tab = await _work_in_games(world)
    unasked = {"there": NOBODY_COULD_TELL}
    assert MORE in await world.block(GAMES, **unasked)
    assert await world.listed(GAMES, **unasked) == ["work out the scores"]
    tools = world.tools(GAMES, **unasked)
    assert (await tools["web_browse"](objective="go on", task=tab))["status"] == "ok"
    # Nothing of its own, and nobody can say whether it may know of more.
    assert await world.listed(FRIENDS, **unasked) == "unavailable"
    assert await world.block(FRIENDS, **unasked) == MORE


async def test_not_knowing_who_shares_where_they_are_changes_no_word_about_the_work(world):
    await _work_in_games(world)

    async def told() -> list[Any]:
        return [(await world.block(key), await world.tools(key)["computer_session_list"]())
                for key in (GAMES, FRIENDS)]

    before = await told()
    world.fault = "circles"
    assert await told() == before
    assert "ran `python scores.py`" in before[0][0] and before[1][1]["status"] == "nothing_found"


async def test_what_is_open_is_told_through_an_outage_and_said_to_be_perhaps_not_all(world):
    tab = await _work_in_games(world)
    world.fault = GAMES
    got = await world.tools(GAMES)["computer_session_list"]()
    assert [s["objective"] for s in got["sessions"]] == ["work out the scores"]
    assert "may be more" in got["note"]
    block = await world.block(GAMES)
    assert "ran `python scores.py`" in block and MORE in block
    # Friends has none: it is not said that there is none, nor that a task does not exist.
    assert await world.listed(FRIENDS) == "unavailable" and await world.block(FRIENDS) == MORE
    friends, never = world.tools(FRIENDS), str(uuid.uuid4())
    for call in (friends["computer_cancel"], friends["computer_capture"],
                 lambda task: friends["web_browse"](objective="go on", task=task)):
        got = await call(task=tab)
        assert got == await call(task=never) and got["status"] == "unavailable"
        assert "who may know" in got["reason"]
    assert [t.status for t in world.rig.tabs.rows.values()] == ["open"]


async def test_a_place_that_is_no_room_of_hers_is_told_nothing(world):
    await _work_in_games(world)
    del world.people[GAMES]
    world.people["other"] = {ANNA}
    tools = world.tools(GAMES, there={ANNA})
    got = await tools["computer_session_list"]()
    assert got["status"] == "unavailable" and "who may know" in got["reason"]
    assert await world.block(GAMES, there={ANNA}) == ""


async def test_tabs_that_cannot_be_read_are_unavailable_and_not_missing(world, monkeypatch):
    tab = await _work_in_games(world)

    async def down(*_: Any) -> Any:
        raise OSError("the store is down")

    monkeypatch.setattr(world.rig.tabs, "for_task", down)
    tools = world.tools(GAMES)
    for got in (await tools["computer_cancel"](task=tab), await tools["computer_capture"](task=tab),
                await tools["web_browse"](objective="go on", task=tab)):
        assert got["status"] == "unavailable" and "could not be read" in got["reason"]


async def test_somebody_nora_does_not_know_closes_the_other_rooms_and_not_the_place_itself(world):
    await _work_in_games(world)
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    assert await world.listed(GAMES, there={ANNA, BEN, "stranger"}) == ["work out the scores"]


async def test_a_pass_over_the_unit_sees_all_rooms_and_its_own_work_is_no_single_rooms(world):
    await _work_in_games(world)
    before = await world.block(GAMES)
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    # A reflection is bound to one room of the unit and answers nobody there.
    thinking = world.tools(FRIENDS, "", dream="cognition")
    assert set(await world.listed(FRIENDS, dream="cognition")) == {
        "plan the trip", "work out the scores"}
    await thinking["computer_run"](command="compare the rooms")
    page = await thinking["web_browse"](objective="look", start_url="https://both.example")
    again = await thinking["web_browse"](objective="go on", task=page["task"])
    assert again["status"] == "ok", "it may go on with its own page"
    friends = await world.block(FRIENDS)
    assert "compare the rooms" not in friends and page["task"] not in friends
    assert page["task"] in await world.block(GAMES) and page["task"] not in before
    assert work_rooms("signal", FRIENDS, "dreamer:cognition") == ()


async def test_the_tab_limit_counts_the_tabs_of_every_room(world):
    await _work_in_games(world)
    for n in range(MAX_PAGE_TARGETS - 1):
        page = await world.tools(FRIENDS)["web_browse"](
            objective="trip", start_url=f"https://trip.example/{n}")
        assert page["status"] == "ok"
    for key in (FRIENDS, GAMES):
        got = await world.tools(key)["web_browse"](
            objective="one more", start_url="https://more.example")
        assert (got["status"], got["reason"]) == ("unavailable", "cap"), key


async def test_the_computer_stops_only_when_the_work_of_every_room_is_idle(world, monkeypatch):
    async def stopped(_scope: str) -> bool:
        return True

    monkeypatch.setattr(world.rig.manager, "_stop_guest", stopped)
    await _work_in_games(world)
    world.at = NOW + timedelta(minutes=8)
    await world.tools(FRIENDS)["web_browse"](objective="trip", start_url="https://trip.example")
    for tab in list(world.rig.tabs.rows.values()):  # the browser's own clock stands still
        if tab.rooms == (f"signal:{FRIENDS}",):
            world.rig.tabs.rows[tab.id] = replace(tab, last_activity_at=world.at)
    assert await world.rig.manager.sweep(now=NOW + timedelta(minutes=11)) == 1
    assert {t.rooms: t.status for t in world.rig.tabs.rows.values()} == {
        (f"signal:{GAMES}",): "expired", (f"signal:{FRIENDS}",): "open"}
    assert "idle-stop" not in world.host.asked
    assert await world.rig.manager.sweep(now=NOW + timedelta(minutes=19)) == 1
    assert "idle-stop" in world.host.asked


async def test_the_session_sweep_ends_the_idle_work_of_every_room(world):
    await _work_in_games(world)
    world.runtime.tmux_by_scope.clear()
    world.runtime.processes_by_scope.clear()
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    world.at += timedelta(hours=25)
    sweeper = ComputerSessionSweeper(
        sessions=world.sessions, events=world.events, runtime=world.runtime,
        leases=ComputerLeases(), rules=SweepRules(), clock=lambda: world.at, metrics=Metrics())
    assert await sweeper.sweep_once() == 2
    assert await world.sessions.open_sessions(limit=9) == []


async def test_a_private_chat_with_a_computer_of_its_own_is_told_of_both(world):
    world.own_chat = True
    tab = await _work_in_games(world)
    await world.tools(ANNA, "write my diary")["computer_write"](path="diary.txt", content="dear")
    assert set(await world.listed(ANNA)) == {"write my diary", "work out the scores"}
    block = await world.block(ANNA)
    assert "file diary.txt" in block and tab in block
    assert "tmux" not in block and "file scores.csv" not in block, "the unit's carry no room"
    world.at += timedelta(hours=1)
    shown = {s["objective"]: s["status"] for s in (
        await world.tools(ANNA)["computer_session_list"]())["sessions"]}
    assert shown == {"write my diary": "idle", "work out the scores": "running unknown"}
    later = await world.block(ANNA)
    assert "open task, idle" in later and "open task, running unknown" in later
    assert await world.listed(GAMES) == ["work out the scores"]
    assert "diary" not in await world.block(GAMES)
    # The page is on the unit's computer, which her chat does not drive.
    got = await world.tools(ANNA)["web_browse"](objective="go on", task=tab)
    assert (got["status"], got["reason"]) == ("unavailable", "expired")


async def test_a_queued_task_is_judged_by_who_is_in_the_room_when_it_runs(world):
    tab = await _work_in_games(world)
    world.people["pair"] = {ANNA, BEN}

    async def queued() -> Any:
        world.at += timedelta(seconds=1)
        return (await world.admission.submit(
            scope=SCOPE, kind="browse",
            payload={"tool": "web_browse", "args": {"objective": "go on", "task": tab}},
            origin={"platform": "signal", "conversation_id": "pair", "actor": "tag",
                    "conversation_type": "group", "requester_person_id": ANNA})).task

    busy = await world.admission.submit(scope=SCOPE, kind="native", payload={}, origin={})
    first, second = await queued(), await queued()
    await world.admission.run_segment(busy.task, asyncio.sleep(0, {"status": "ok"}))
    assert (await world.run_queued(first))["status"] == "ok"
    [page] = world.rig.tabs.rows.values()
    world.people[GAMES] = {ANNA}  # Ben left before its turn came
    got = await world.run_queued(second)
    assert (got["status"], got["reason"]) == ("unavailable", "expired")
    assert world.rig.tabs.rows[page.id].detail == page.detail, "nobody went on with it"


async def test_a_task_that_ends_later_keeps_what_the_turn_that_gave_it_had_looked_into(world):
    found, jobs = message(f"signal:{FRIENDS}"), FakeComputeJobStore()
    world.tasks._outbox = jobs
    with gathering(f"signal:{GAMES}"):
        note_looked_up(Lineage.of({ROW: (found,)}))
        await world.tools(GAMES, "work out the scores")["computer_run"](command="ls")
    [task] = world.tasks.rows.values()
    later = world.tasks.rows[task.id] = replace(task, delivered_at=None)
    await deliver_computer_task(later, jobs=jobs, tasks=world.tasks, clock=lambda: world.at)
    [job] = world.tasks.filed_jobs
    assert {found, message(f"signal:{GAMES}")} <= set(job_sources(job, None)[0].entries())


async def test_a_pass_over_the_unit_leaves_files_untold_once_one_of_its_rooms_has_left(world):
    world.people[FRIENDS] = {ANNA, BEN}
    world.runtime.start_tmux(SCOPE, "comparing", running=True)
    await world.tools(FRIENDS, "", dream="cognition")["computer_write"](path="all.csv", content="1")
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    assert "file all.csv" in await world.block(FRIENDS)
    del world.people[GAMES]
    left = await world.block(FRIENDS)
    assert "ran `ls trip`" in left and "all.csv" not in left and "comparing" not in left


async def test_a_row_that_a_store_should_not_have_found_is_kept_back(world, monkeypatch, caplog):
    tab = await _work_in_games(world)
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    everywhere = {f"signal:{FRIENDS}", f"signal:{GAMES}"}
    for store, name in ((world.sessions, "for_scope"), (world.events, "for_scope"),
                        (world.events, "for_session"), (world.rig.tabs, "for_rooms")):
        real = getattr(store, name)
        monkeypatch.setattr(store, name, lambda real=real, **asked: real(
            **{**asked, "rooms": everywhere}))
    block = await world.block(FRIENDS)
    assert "ls trip" in block and "scor" not in block and tab not in block
    assert await world.listed(FRIENDS) == ["plan the trip"]
    assert "kept back" in caplog.text
