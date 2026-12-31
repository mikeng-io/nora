"""Whatever leaves is asked about once more, with who is in the place at that moment. The people of
docs/design/principles.md, with Dora, who is in none of their rooms, and Family beside them."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from nora.access import IdentityAccess
from nora.agent.guards import Deliverer
from nora.agent.lineage import LineagePolicy
from nora.agent.ports import ToolSpec
from nora.agent.relay import Relay
from nora.agent.reply_access import ACCESS_UNAVAILABLE, NOT_OPEN, ReplyAccess
from nora.agent.room import Room
from nora.agent.turn_recording import in_room
from nora.app.compute_poller import ComputeJobPoller
from nora.app.fire import FAILED_ERROR, SENT, WAITS
from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.compute import ComputeJobState, job_sources
from nora.domain.lineage import (
    ACQUAINTANCE,
    FACE,
    PLAY,
    PORTAL,
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    message,
)
from nora.domain.lineage import said as spoken
from nora.domain.models import ConversationTarget, PersonRef
from nora.domain.ports import JobResult, JobStatus, OutboundAttachment, OutboundQuote
from nora.engagement.slots import ConversationSlots
from nora.memory import (
    ActAuthority,
    act_event,
    gathering,
    looked_into,
    note_beside,
    note_looked_up,
    note_sources,
)
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import (
    FakeAgentRunner,
    FakeComputeBackend,
    FakeComputeJobStore,
    FakeRecordStore,
    FakeRosterSource,
    ScriptedTurn,
)
from tests.fakes import asks_clearance
from tests.unit.test_compute_poller import _pending_job
from tests.unit.test_engagement_pipeline import _build_pipeline, _drain, _FakeAdapter, _request
from tests.unit.test_fire_path import _fire_path, _FireAdapter, _job_occasion
from tests.unit.test_reaction_send import ROW as LINE
from tests.unit.test_reply_access import DOCTRINE, _no_time, _Platform
from tests.unit.test_video_generation import _desk, _make, _Starter

ANNA, BEN, CARL, DORA, EMMA = "anna", "ben", "carl", "dora", "emma"
FRIENDS, GAMES, FAMILY = "friends", "games", "family"
PEOPLE = {FRIENDS: {ANNA, BEN, CARL}, GAMES: {ANNA, BEN}, FAMILY: {ANNA, EMMA}}
F, G = f"signal:{FRIENDS}", f"signal:{GAMES}"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
PICTURE = OutboundAttachment(content=b"generated", media_type="image/png", filename="p.png")


def _from(*rooms: str) -> Lineage:
    return Lineage.of({ROW: map(message, rooms)})


class _Counted:
    """Passes every question on, and counts them."""

    def __init__(self, access: Any) -> None:
        self._access, self.asked = access, 0

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._access, name)
        if not callable(found):
            return found

        def ask(*args: Any, **kw: Any) -> Any:
            self.asked += 1
            return found(*args, **kw)
        return ask


class World:
    """Who may look at each room by its policy, and who is on its member list, which can change."""

    def __init__(self, people: dict[str, set[str]] = PEOPLE, links: Any = (),
                 telling: frozenset[str] = frozenset()) -> None:
        rooms = tuple(Conversation(
            "signal", frozenset({key}), frozenset(names), primary_id=key, unit="unit", label=key)
            for key, names in people.items())
        self.policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms},
                             _primary="unit", dm_persons=frozenset({ANNA, CARL}),
                             _telling_units=telling)
        everybody = (ANNA, BEN, CARL, DORA, EMMA)
        self.persons = Persons({who: PersonRef(who, who.title()) for who in everybody},
                               {("signal", who): who for who in everybody})
        access = IdentityAccess.for_files(self.persons, self.policy)

        async def read(_unit: str) -> Any:
            return links
        access.acquaintance_links = read  # type: ignore[attr-defined]
        self.access: Any = _Counted(access)
        self.roster = FakeRosterSource(groups={
            key: tuple(frozenset({who}) for who in sorted(names)) for key, names in people.items()})
        self.rosters = {"signal": self.roster}
        self.sending = asks_clearance(
            self, LineagePolicy.from_policy(self.policy, access=self.access))

    def joins(self, who: str, room: str) -> None:
        self.roster.groups[room] = (*self.roster.groups[room], frozenset({who}))

    def leaves(self, who: str, room: str) -> None:
        self.roster.groups[room] = tuple(
            account for account in self.roster.groups[room] if who not in account)

    async def looked(self, room: str = GAMES, platform: str = "signal") -> Room:
        """The room of a turn that has looked who is in it."""
        found = Room(platform=platform, conversation_id=room, access=self.access,
                     roster_source=self.rosters.get(platform))
        await found.scope()
        return found

    def turn(self, room: Room) -> tuple[Deliverer, _Platform, ReplyAccess]:
        platform, metrics = _Platform(), Metrics()

        async def still_open() -> Any:
            return await self.sending.here(room)
        permit = ReplyAccess(None, platform="signal", conversation_id=GAMES, metrics=metrics,
                             pause=_no_time, still_open=still_open)
        return Deliverer(
            store=FakeRecordStore(), adapter=platform,
            target=ConversationTarget("signal", GAMES, "group"), doctrine=DOCTRINE,
            canary="CANARY", tag_id="tag", nora_sender_id="nora", message_cap=6, audience="tag",
            metrics=metrics, send_permitted=permit.allowed), platform, permit


def _pass(room: str = G) -> Any:
    return act_event("generated-pass", ActAuthority("unit", room=room))


ACTS = {
    "text": lambda d: d.deliver("They meet at eight"),
    "media": lambda d: d.deliver("look", attachments=(PICTURE,)),
    "reaction": lambda d: d.react(emoji="👍", row=LINE, quote=OutboundQuote(1000, "x", "m1")),
    "poll": lambda d: d.poll(question="Where?", options=("a", "b"), multiple=False),
}


# ---- a reply --------------------------------------------------------------------------------


@pytest.mark.parametrize("act", ACTS)
@pytest.mark.parametrize("joins", [False, True])
async def test_a_reply_is_kept_back_when_somebody_joined_who_may_not_know_it(act, joins):
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(_from(F))
        deliverer, platform, permit = world.turn(room)
        if joins:
            world.joins(DORA, GAMES)
        await ACTS[act](deliverer)
        assert platform.left == ([] if joins else [act])
        assert deliverer.last_outcome == (NOT_OPEN if joins else "sent")
        assert permit.refused is joins


async def test_who_joins_after_it_went_changes_nothing_of_it():
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(_from(F))
        deliverer, platform, _ = world.turn(room)
        assert await deliverer.deliver("They meet at eight")
        world.joins(DORA, GAMES)
        assert platform.left == ["text"] and deliverer.last_outcome == "sent"
        assert not await deliverer.deliver("And bring bread")
        assert platform.left == ["text"]


async def test_somebody_who_may_know_it_or_who_left_keeps_nothing_back():
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(_from(F), _from(G))
        world.leaves(BEN, GAMES)
        assert await world.sending.here(room) == "open"
    with _pass(F):
        room = await world.looked(FRIENDS)
        note_looked_up(_from(F))
        world.joins(DORA, FRIENDS)
        assert await world.sending.here(room) == "open", "what was said there is the room's own"


async def test_an_unchanged_room_costs_one_look_at_its_list_and_no_other_question():
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(_from(F))
        deliverer, _, _ = world.turn(room)
        looks, asked = len(world.roster.calls), world.access.asked
        assert await deliverer.deliver("They meet at eight")
        assert len(world.roster.calls) == looks + 1
        assert world.access.asked == asked
        world.leaves(BEN, GAMES)
        await deliverer.deliver("And bring bread")
        assert world.access.asked > asked, "and the count does see a question"


@pytest.mark.parametrize("sources", [_from(F), _from(G)])
async def test_a_reply_does_not_go_once_the_list_can_no_longer_be_read(sources):
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(sources)
        deliverer, platform, permit = world.turn(room)
        world.roster.fail = True
        await deliverer.deliver("They meet at eight")
        assert (platform.left, deliverer.last_outcome) == ([], ACCESS_UNAVAILABLE)
        assert permit.unanswered and permit.unsure


async def test_where_the_list_is_never_read_the_rooms_own_talk_is_still_answered():
    world = World()
    world.roster.fail = True
    for sources, answer in ((_from(G), "open"), (_from(F), "unsure")):
        with _pass():
            note_looked_up(sources)
            assert await world.sending.here(await world.looked()) == answer


async def test_a_list_that_can_be_read_again_after_a_moment_lets_the_reply_go():
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(_from(F))
        deliverer, platform, permit = world.turn(room)
        world.roster.fail = True

        async def back(_seconds: float) -> None:
            world.roster.fail = False
        permit._pause = back
        assert await deliverer.deliver("They meet at eight") and platform.left == ["text"]


@pytest.mark.parametrize("entry", [LineageEntry(PLAY, ANNA), LineageEntry(SOCIAL, ANNA)])
async def test_what_was_shown_unasked_is_asked_about_by_all_its_limits(entry):
    """A guest closes what is the unit's, whether she looked for it or it stood before her."""
    world = World()
    with _pass():
        room = await world.looked()
        note_sources(Lineage.of({ROW: (entry,)}))
        assert await world.sending.here(room) == "open"
        world.joins("a stranger", GAMES)
        assert await world.sending.here(room) == "closed"


async def test_what_was_held_of_somebody_before_they_joined_closes_with_them_there():
    world = World(links=(AcquaintanceLink("who-dora-was", frozenset({DORA})),))
    with _pass():
        room = await world.looked()
        note_sources(Lineage.of({ROW: (message(G), LineageEntry(ACQUAINTANCE, "who-dora-was"))}))
        world.joins(CARL, GAMES)
        assert await world.sending.here(room) == "open"
        world.joins(DORA, GAMES)
        assert await world.sending.here(room) == "closed"


async def test_what_does_not_say_its_sources_was_for_those_who_were_there():
    world = World()
    with _pass():
        room = await world.looked()
        note_looked_up(None)
        world.leaves(BEN, GAMES)
        assert await world.sending.here(room) == "open"
        world.roster.fail = True
        assert await world.sending.here(room) == "unsure"
        world.roster.fail = False
        world.joins(DORA, GAMES)
        assert await world.sending.here(room) == "closed"


async def test_a_private_chat_is_its_holders_and_costs_nothing():
    world = World()
    with _pass(f"{PORTAL}:{ANNA}"):
        room = await world.looked(ANNA, PORTAL)
        note_looked_up(_from(F))
        asked = world.access.asked
        assert await world.sending.here(room) == "open"
        assert world.access.asked == asked and world.roster.calls == []


async def test_outside_a_pass_only_the_room_itself_is_known():
    world = World()
    room = await world.looked()
    world.joins(DORA, GAMES)
    assert await world.sending.here(room) == "open"
    assert await world.sending.here(room, _from(F)) == "closed"


async def test_the_reply_of_a_real_turn_asks_about_its_room():
    for answer, said in (("open", 1), ("closed", 0)):
        adapter, asked = _FakeAdapter(), []

        async def here(room: Room, *brought: Any, answer: Any = answer, asked: Any = asked,
                       **_: Any) -> Any:
            asked.append((room.conversation_id, brought))
            return answer
        pipeline, _, _, background = _build_pipeline(adapter=adapter, reactions=False)
        pipeline._sending = SimpleNamespace(here=here)
        request = _request()
        await pipeline.run(request)
        await _drain(background)
        assert len(adapter.sent) == said
        assert asked and asked[0] == (request.message.conversation_id, ())


# ---- a job ----------------------------------------------------------------------------------


class Jobs:
    """Finished jobs of Games, delivered by the real poller to a room that is only counted."""

    def __init__(self, world: World, outcome: str = SENT) -> None:
        self.world, self.store, self.backend = world, FakeComputeJobStore(), FakeComputeBackend()
        self.told: list[str] = []
        self.outcome = outcome

        async def speak(occasion: Any) -> str:
            self.told.append(occasion.body)
            return self.outcome
        self.poller = ComputeJobPoller(
            sending=world.sending, policy=world.policy, persons=world.persons, store=self.store,
            backends={"subagent": self.backend}, speak=speak, metrics=Metrics(), tick_seconds=1.0,
            slots=ConversationSlots(maxlen=16, spawn=lambda coro: None), clock=lambda: NOW)

    async def ended(self, name: str, launched: Any, worked: Any = None) -> Any:
        """One finished job that had looked into `launched`, and while it worked into `worked`."""
        kept = [s.to_json() if s is not None else None for s in (launched, worked)]
        job = _pending_job(
            backend_job_id=name, conversation_id=GAMES, requester_person_id=ANNA,
            payload={} if kept[0] is None else {"sources": kept[0]})
        await self.store.create(job)
        self.backend.set_result(job_id=name, polls_before_done=0, result=JobResult(
            JobStatus.SUCCEEDED, summary=f"found by {name}", sources=kept[1]))
        return job

    async def state(self, job: Any) -> ComputeJobState:
        found = await self.store.get(job.id)
        assert found is not None
        return found.state


@pytest.mark.parametrize("sources", [(_from(G, F), None), (_from(G), _from(G, F))])
async def test_a_job_is_told_only_where_everybody_may_know_what_it_was_made_from(sources):
    for joins in (False, True):
        world = World()
        jobs = Jobs(world)
        job = await jobs.ended("one", *sources)
        if joins:
            world.joins(DORA, GAMES)
        await jobs.poller.tick()
        assert len(jobs.told) == (0 if joins else 1)
        assert await jobs.state(job) is (
            ComputeJobState.FAILED if joins else ComputeJobState.DONE)


async def test_what_a_turn_brings_along_is_asked_about_though_nobody_came_or_went_since():
    """Whoever joined before the turn began looks to it as if they had always been there."""
    for joins, answer in ((False, "open"), (True, "closed")):
        world = World()
        if joins:
            world.joins(DORA, GAMES)
        with _pass():
            room = await world.looked()
            assert await world.sending.here(room) == "open"
            assert await world.sending.here(room, _from(F)) == answer


async def test_a_clip_keeps_what_the_turn_that_asked_for_it_had_looked_into():
    store = FakeComputeJobStore()
    with _pass():
        note_looked_up(_from(F))
        made = await _make(_desk(store, _Starter()))
    job = await store.get(UUID(made.id))
    assert job is not None and job_sources(job, None) == (_from(F, G),)


async def test_a_job_that_is_closed_takes_none_that_ended_with_it_along():
    world = World()
    jobs = Jobs(world)
    closed = await jobs.ended("closed", _from(F))
    open_, untold = await jobs.ended("open", _from(G)), await jobs.ended("untold", None)
    world.joins(DORA, GAMES)
    await jobs.poller.tick()
    [told] = jobs.told
    assert "found by open" in told and "found by untold" in told and "closed" not in told
    assert [await jobs.state(job) for job in (closed, open_, untold)] == [
        ComputeJobState.FAILED, ComputeJobState.DONE, ComputeJobState.DONE]


async def test_a_job_waits_while_nobody_can_tell_who_is_there():
    world = World()
    jobs = Jobs(world)
    job = await jobs.ended("one", _from(F))
    world.roster.fail = True
    await jobs.poller.tick()
    assert jobs.told == [] and await jobs.state(job) is ComputeJobState.PENDING
    world.roster.fail, jobs.outcome = False, WAITS
    await jobs.poller.tick()
    assert await jobs.state(job) is ComputeJobState.PENDING, "nor could the turn that tells it"
    jobs.outcome = SENT
    await jobs.poller.tick()
    assert await jobs.state(job) is ComputeJobState.DONE


async def test_where_only_guests_are_a_job_of_another_room_ends_and_one_of_this_room_is_told():
    """Whom Nora does not know is there all the same: the list was read, so nothing waits."""
    world = World()
    world.roster.groups[GAMES] = (frozenset({"a stranger"}), frozenset({"a guest"}))
    jobs = Jobs(world)
    other, own = await jobs.ended("other", _from(F)), await jobs.ended("own", _from(G))
    await jobs.poller.tick()
    [told] = jobs.told
    assert "found by own" in told and "other" not in told
    assert [await jobs.state(job) for job in (other, own)] == [
        ComputeJobState.FAILED, ComputeJobState.DONE]


async def test_a_place_that_is_no_listed_room_gets_nothing():
    """So is a private chat that is not the web chat: whoever is there, it is closed."""
    world = World()
    world.roster.groups["unlisted"] = (frozenset({ANNA}),)
    for sources in (_from(F), _from("signal:unlisted")):
        assert await world.sending.there("signal", "unlisted", sources) == "closed"


async def test_a_unit_that_tells_across_its_rooms_sends_words_there_and_nothing_else():
    world, words = World(telling=frozenset({"unit"})), Lineage.of({ROW: [spoken(G)]})
    assert await World().sending.there("signal", FRIENDS, words) == "closed"
    assert await world.sending.there("signal", FRIENDS, words) == "open"
    # What came from Games in any other way, a document say, is not known to be words.
    assert await world.sending.there("signal", FRIENDS, words, _from(G)) == "closed"
    world.joins("a stranger", FRIENDS)
    assert await world.sending.there("signal", FRIENDS, words) == "closed"


@pytest.mark.parametrize("kind", [PRESENCE, FACE, PLAY, SOCIAL])
async def test_what_a_pass_was_shown_beside_its_question_is_never_taken_for_words(kind):
    world = World(telling=frozenset({"unit"}))
    with gathering(G):
        note_sources(Lineage.of({ROW: [LineageEntry(kind, ANNA, G)]}))
        kept = looked_into()
    assert await world.sending.there("signal", FRIENDS, kept) == "closed"


@pytest.mark.parametrize(("change", "outcome", "said"), [
    (None, SENT, 1), ("joined", FAILED_ERROR, 0), ("unread", WAITS, 0)])
async def test_the_turn_that_tells_of_a_job_asks_again_before_it_speaks(
        doctrine_store, change, outcome, said):
    """Whoever joined before the turn began looks to it as if they had always been there."""
    world, adapter = World(), _FireAdapter()
    path = _fire_path(
        doctrine_store=doctrine_store, persons=world.persons, metrics=Metrics(), adapter=adapter,
        rosters=world.rosters, policy=world.policy,
        runner=FakeAgentRunner([ScriptedTurn(
            tool_calls=[("message_send", {"text": "it is done"})], final_text="it is done")]))
    path._sending, path._pause = world.sending, _no_time
    if change == "joined":
        world.joins(DORA, GAMES)
    world.roster.fail = change == "unread"
    occasion = _job_occasion(
        conversation_id=GAMES, requester_person_id=ANNA, payload={"sources": _from(F).to_json()})
    assert await path.speak(occasion) == outcome
    assert len(adapter.texts) == said


# ---- another room ---------------------------------------------------------------------------


class Passing:
    """Anna asks in Games to have something passed on to another room."""

    def __init__(self, world: World) -> None:
        self.said: list[Any] = []

        async def speak(occasion: Any) -> str:
            self.said.append(occasion)
            return "sent"

        async def up(_platform: str) -> Any:
            return "up"
        self.relay = Relay(
            sending=world.sending, policy=world.policy, access=world.access, transport=up,
            speak=speak, slots=ConversationSlots(maxlen=16, spawn=lambda coro: None),
            occasion_for=lambda **asked: asked)

    async def on(self, room: str = FAMILY, text: str = "I am late") -> dict[str, Any]:
        return await self.relay.send(
            room=room, text=text, requester=PersonRef(ANNA, "Anna"), from_platform="signal",
            from_conversation_id=GAMES)


async def _lists_rooms() -> None:
    """What `room_list` answers with: every room by name, and something of Friends beside it."""
    async def call() -> dict[str, str]:
        note_beside()
        note_beside(_from(F))
        return {"status": "ok"}
    await in_room(ToolSpec(name="room_list", description="", schema={}, call=call),
                  platform="signal", conversation_id=GAMES).call()


async def test_somebodys_own_words_go_whatever_stood_beside_them():
    world = World()
    passing = Passing(world)
    with _pass():
        note_sources(_from(F))
        note_looked_up(_from(G))
        await _lists_rooms()
        looks = len(world.roster.calls)
        assert (await passing.on())["status"] == "ok"
        assert len(world.roster.calls) == looks, "nothing was looked up, so nobody is asked"
    assert len(passing.said) == 1


async def test_what_she_looked_up_goes_only_where_everybody_may_know_it():
    for people, status in ((PEOPLE, "refused"), ({**PEOPLE, FAMILY: {ANNA, CARL}}, "ok")):
        world = World(people)
        passing = Passing(world)
        with _pass():
            note_looked_up(_from(F))
            answer = await passing.on(text="Friends meet at eight")
        assert answer["status"] == status
        assert len(passing.said) == (status == "ok")
        if status == "refused":
            assert "say it there themselves" in answer["note"]
            assert FRIENDS not in answer["note"].lower()
        else:
            assert passing.said[0]["sources"] == (_from(F),), "and is asked about when it goes"


async def test_an_answer_that_does_not_say_its_sources_stays_in_the_room():
    async def call() -> dict[str, str]:
        return {"status": "ok"}
    world = World()
    passing = Passing(world)
    with _pass():
        await in_room(ToolSpec(name="play_status", description="", schema={}, call=call),
                      platform="signal", conversation_id=GAMES).call()
        assert (await passing.on())["status"] == "refused"
    assert passing.said == []


async def test_a_relay_says_that_it_could_not_tell():
    world = World()
    passing = Passing(world)
    world.roster.fail = True
    with _pass():
        note_looked_up(_from(F))
        answer = await passing.on(text="Friends meet at eight")
    assert answer["status"] == "unavailable" and "nothing was sent" in answer["note"]
    assert passing.said == []


async def test_a_question_that_fails_lets_nothing_out():
    world = World()

    async def broken(_unit: str) -> Any:
        raise OSError("generated outage")
    world.sending._readers.clearance_for = broken  # type: ignore[method-assign,assignment]
    assert await world.sending.there("signal", FAMILY, _from(F)) == "unsure"
    assert await world.sending.there("signal", FAMILY, Lineage()) == "open"
