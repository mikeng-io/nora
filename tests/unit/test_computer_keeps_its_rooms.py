"""Work on a computer that rooms share is told, resumed and stopped only where Clearance opens the
room it is from. The people are those of `docs/design/principles.md`; the tools, the block and the
browser's tabs are the real ones over in-memory stores."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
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
from nora.app.computer_queue import ComputerAdmission
from nora.domain.computer import BrowseOutcome, computer_unit_scope
from nora.domain.computer_context import ComputerContextCaps, ComputerView
from nora.domain.computer_rooms import work_rooms
from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.engagement.computer_context import ComputerContextReader
from nora.engagement.context import TranscriptInjection
from nora.language.computer_render import render_computer
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import (
    FakeBlobStore,
    FakeComputerEventStore,
    FakeComputerSessionStore,
    FakeComputerTaskStore,
    FakeRecordStore,
    FakeRosterSource,
    FakeSandboxRuntime,
    FakeStreamRedis,
)
from tests.unit.test_scoped_computer import _register, _wired

ANNA, BEN, CARL = "anna", "ben", "carl"
FRIENDS, GAMES = "friends", "games"
UNIT = "unit"
SCOPE = computer_unit_scope(UNIT)
PEOPLE = {FRIENDS: {ANNA, BEN, CARL}, GAMES: {ANNA, BEN}}
NOW = datetime(2026, 2, 1, 12, tzinfo=UTC)
NOBODY_COULD_TELL: frozenset[str] = frozenset({"unasked"})


class Browser:
    """A page opened and left open, as a browse task does it."""

    def __init__(self, manager: Any) -> None:
        self.manager = manager

    async def browse(self, *, scope, objective, start_url=None, task_id=None, record=None):
        owner = task_id or uuid.uuid4()
        async with self.manager.acquire(scope, owner, must_exist=task_id is not None) as bound:
            bound.page.cdp.targets[bound.page.target_id]["url"] = start_url or "https://b.example"
            return BrowseOutcome("ok", answer="seen", url=start_url or "",
                                 task_id=str(owner), tab=bound.page.target_id)


class World:
    """One unit whose computer Friends and Games share."""

    def __init__(self, monkeypatch) -> None:
        self.people: dict[str, set[str]] = {room: set(who) for room, who in PEOPLE.items()}
        self.at = NOW
        self.runtime = FakeSandboxRuntime(clock=lambda: self.at)
        self.tasks = FakeComputerTaskStore()
        self.sessions = FakeComputerSessionStore(tasks=self.tasks)
        self.events = FakeComputerEventStore(sessions=self.sessions)
        self.admission = ComputerAdmission(
            tasks=self.tasks, redis=FakeStreamRedis(), clock=lambda: self.at,
            reconcile=lambda scope: asyncio.sleep(0, "quiet"))
        self.rig = _wired(monkeypatch, tasks=self.tasks, segments=self.admission)
        _register(self.rig.runtime, scope=SCOPE)
        self.persons = Persons(
            {who: PersonRef(who, who.title()) for who in (ANNA, BEN, CARL)},
            {("signal", who): who for who in (ANNA, BEN, CARL)})
        self.reader = ComputerContextReader(
            sessions=self.sessions, events=self.events, runtime=self.runtime,
            caps=ComputerContextCaps(max_tokens=100_000), clock=lambda: self.at,
            metrics=Metrics(), scope_for=self.scope_for, room_tasks=self.tasks, tasks=self.tasks,
            tabs=self.rig.tabs)

    @staticmethod
    def scope_for(platform, conversation_id, conversation_type, **_: Any) -> str:
        return "" if platform == PORTAL else SCOPE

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
            turn=TurnDeps(
                store=None, conversation_id=key, persons=self.persons, deliverer=None,
                conversation_type="dm" if platform == PORTAL else "group",
                metrics=Metrics(), room=room, question=asks, dream_adaptor=dream),
            collaborators=ToolCollaborators(
                media=MediaDeps(blob_store=FakeBlobStore()),
                memory=MemoryDeps(lineage=LineagePolicy.from_policy(policy, access=access)),
                computer=ComputerDeps(
                    computer=self.runtime, computer_events=self.events,
                    computer_sessions=self.sessions, browser=Browser(self.rig.manager),
                    browser_manager=self.rig.manager, computer_admission=self.admission,
                    computer_scope_for=self.scope_for),
                runtime=RuntimeDeps(unit_for=lambda *_: UNIT, clock=lambda: self.at))))
        return {s.name: s.call for s in specs}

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
            lineage=LineagePolicy.from_policy(policy, access=access), rosters=self.rosters(there))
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


async def test_where_nobody_can_tell_who_is_here_it_is_unavailable_and_never_nothing(world):
    tab = await _work_in_games(world)
    unasked = {"there": NOBODY_COULD_TELL}
    assert await world.block(GAMES, **unasked) == ""
    assert await world.listed(GAMES, **unasked) == "unavailable"
    tools = world.tools(GAMES, **unasked)
    for got in (await tools["computer_cancel"](task=tab), await tools["computer_capture"](task=tab),
                await tools["web_browse"](objective="go on", task=tab)):
        assert got["status"] == "unavailable" and "check" in got["note"]
    assert [t.status for t in world.rig.tabs.rows.values()] == ["open"]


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


async def test_the_sweep_and_the_cap_still_see_every_rooms_work(world):
    await _work_in_games(world)
    await world.tools(FRIENDS, "plan the trip")["computer_run"](command="ls trip")
    assert {s.conversation_id for s in await world.sessions.open_sessions(limit=9)} == {
        FRIENDS, GAMES}
    world.at += timedelta(hours=1)
    assert await world.rig.manager.sweep(now=NOW + timedelta(hours=1)) == 1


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
