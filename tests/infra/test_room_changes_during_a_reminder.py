"""The room of a due reminder changes while the reminder is being written: the room is looked at
once more before the words leave, by the rule that let them be written."""

import asyncio
import contextlib
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from nora.agent.whereis import Circle
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, message
from nora.domain.ports import SendResult
from nora.infra.sql.cognitive_graph_schema import NORA_ACT
from nora.infra.sql.schema import MESSAGES
from nora.memory import pass_shown, seed_pass_shown
from nora.policy import Policy
from nora.testing import FakeRosterSource
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_proactive_claims import claim_rows, seed_due
from tests.infra.test_proactive_pass import _SEND, NOW, ScriptedRunner, _group_with_roster, setup
from tests.infra.test_retrieval_scope import DM, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import refuse_count
from tests.infra.test_unfinished_reminders import _withdraw
from tests.unit.test_cognition_observability import traced_spans as traced_spans

STRANGER = "generated-stranger"
JOINED = (OTHER, STRANGER)
#: Is not in the room, and shares their location with OTHER and nobody else.
ABSENT = "generated-absent"
#: What only OTHER may be shown in this room.
HIDDEN = {"other-room": message(f"signal:{OTHER_ROOM}"),
          "place": LineageEntry(PRESENCE, ABSENT, None)}
_HELD = {"status": "held_for_review", "note": "The message was held. Do not resend it."}


def _lineage(basis):
    return Lineage.of({ROW: (HIDDEN[basis],)}).to_json()


def _enter(roster, members):
    if members is None:
        roster.groups.pop(ROOM, None)
    else:
        roster.groups[ROOM] = tuple(frozenset({member}) for member in members)


class _Turn(ScriptedRunner):
    """A script whose steps are tool calls, or functions run between them."""

    async def invoke(self, **call):
        async def between(step):
            if (work := step()) is not None:
                await work

        step = SimpleNamespace(tool_name="between", _tool_func=between)
        return await super().invoke(**{**call, "tools": [*call["tools"], step]})


def _between(step):
    return ("between", {"step": step})


async def _world(scenario, basis=None):
    """A due reminder for OTHER, alone in the room, resting on `basis` or on nothing hidden."""
    scenario, roster = _group_with_roster(scenario, (OTHER,), listed=frozenset({OTHER}))
    await seed_due(scenario, **({} if basis is None else {"lineage": _lineage(basis)}))
    return scenario, roster


def _setup(scenario, runner, roster, **settings):
    circle = Circle("fixture-circle", frozenset({OTHER, ABSENT}))
    return setup(scenario, runner, roster=roster, circles=(circle,), **settings)


async def _assert_held(scenario, poller, sender):
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"], sender.sent) == ("released", 0, [])
    assert await poller.left(UNIT) == NOW + timedelta(minutes=5)


@pytest.mark.parametrize("basis", HIDDEN)
@pytest.mark.parametrize("members", [(OTHER, PERSON), JOINED, None],
                         ids=["a known person joins", "a stranger joins", "members unread"])
async def test_a_reminder_waits_when_its_room_may_no_longer_hear_it_and_is_said_once(
    scenario, basis, members,
):
    scenario, roster = await _world(scenario, basis)
    now, runner = NOW, _Turn((_between(lambda: _enter(roster, members)), _SEND), (_SEND,))
    poller, sender, services = _setup(scenario, runner, roster, now=lambda: now)
    await poller.look(UNIT)
    await _assert_held(scenario, poller, sender)
    # Nothing was started, so nothing is left open; and Nora is told that it did not go.
    assert await _rows(scenario.engine, NORA_ACT) == {}
    assert not any(row["is_nora"] for row in (await _rows(scenario.engine, MESSAGES)).values())
    assert runner.results[-1] == _HELD
    for _ in range(2):
        now += timedelta(minutes=5)
        await poller.look(UNIT)
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"], len(runner.calls)) == ("released", 0, 1)

    _enter(roster, (OTHER,))
    for _ in range(2):
        now += timedelta(days=1)
        await poller.look(UNIT)
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("closed", 0)
    assert sender.texts == ["Generated reminder"]
    assert services.metrics.get("nora_proactive_stimulus_parked_total") == 0


async def test_a_stranger_who_joins_stops_no_reminder_of_where_somebody_in_the_room_was(scenario):
    """Location is the room's own switch, whoever else is there."""
    scenario, roster = await _world(scenario)
    await scenario.claim("place", content={"text": "Generated place"}, lineage=Lineage.of(
        {ROW: (LineageEntry(PRESENCE, OTHER, None),)}).to_json())
    await write_edge(scenario, "scheduled", "place", "rests_on")
    runner = _Turn((_between(lambda: _enter(roster, JOINED)), _SEND))
    poller, sender, _ = _setup(scenario, runner, roster)
    await poller.look(UNIT)
    assert "Generated place" in runner.calls[0]["tag_message"]
    assert sender.texts == ["Generated reminder"]


async def test_a_reminder_waits_when_only_what_it_rests_on_is_hidden_from_who_joined(scenario):
    scenario, roster = await _world(scenario)
    await scenario.claim("hidden-basis", content={"text": "Generated claim"},
                         lineage=_lineage("place"))
    await write_edge(scenario, "scheduled", "hidden-basis", "rests_on")
    runner = _Turn((_between(lambda: _enter(roster, JOINED)), _SEND))
    poller, sender, _ = _setup(scenario, runner, roster)
    await poller.look(UNIT)
    assert "Generated claim" in runner.calls[0]["tag_message"]
    await _assert_held(scenario, poller, sender)


@pytest.mark.parametrize(("first", "members", "waits"), [
    pytest.param((), JOINED, False, id="joined, and all of it is the room's own"),
    pytest.param((_between(lambda: seed_pass_shown(("generated-unknown",))),), JOINED, True,
                 id="joined, and a row that was shown is not found"),
    pytest.param((("member_list", {}),), JOINED, True,
                 id="joined after a tool answered for who was here"),
    pytest.param((_between(lambda: pass_shown().clear()),), JOINED, True,
                 id="joined, and what was shown is not known"),
    pytest.param((), (), True, id="nobody listed"),
    pytest.param((), None, True, id="members unread"),
])
async def test_what_everybody_in_the_room_may_hear_waits_only_when_who_hears_what_is_not_known(
    scenario, first, members, waits,
):
    scenario, roster = await _world(scenario)
    runner = _Turn((*first, _between(lambda: _enter(roster, members)), _SEND))
    poller, sender, _ = _setup(scenario, runner, roster)
    await poller.look(UNIT)
    if waits:
        await _assert_held(scenario, poller, sender)
    else:
        assert sender.texts == ["Generated reminder"]


async def test_a_row_withdrawn_from_everybody_does_not_make_a_reminder_wait(scenario):
    scenario, roster = await _world(scenario)
    await scenario.item("withdrawn", body="Generated item")
    runner = _Turn((
        _between(lambda: seed_pass_shown(("withdrawn",))),
        _between(lambda: _withdraw(scenario, "withdrawn")),
        _between(lambda: _enter(roster, JOINED)), _SEND,
    ))
    poller, sender, _ = _setup(scenario, runner, roster)
    await poller.look(UNIT)
    assert sender.texts == ["Generated reminder"]


@pytest.mark.parametrize("listed", [frozenset({OTHER, PERSON}), None],
                         ids=["the list gains who joined", "the list cannot be read"])
async def test_a_reminder_waits_when_the_rooms_own_list_changes_with_who_is_in_it(
    scenario, listed,
):
    scenario, roster = await _world(scenario, "other-room")

    def change():
        _enter(roster, (OTHER, PERSON))
        policy = poller._landing._policy
        reloaded = Policy(tuple(replace(room, persons=listed) if room.primary_id == ROOM else room
                                for room in policy.rooms()))
        object.__setattr__(policy, "registry", reloaded.registry)

    poller, sender, _ = _setup(scenario, _Turn((_between(change), _SEND)), roster)
    await poller.look(UNIT)
    await _assert_held(scenario, poller, sender)


@pytest.mark.parametrize(("room", "reads"), [("group", 2), ("dm", 0)])
async def test_an_unchanged_room_costs_one_more_member_read_and_hears_its_reminder(
    scenario, room, reads,
):
    scenario, roster = _group_with_roster(scenario, (OTHER,), listed=frozenset({OTHER}))
    where = {"lineage": _lineage("place")} if room == "group" else {
        "origin_room": None, "owed_to": OTHER}
    await seed_due(scenario, **where)
    runner = _Turn((("member_list", {}), _SEND) if room == "group" else (_SEND,))
    poller, sender, _ = _setup(scenario, runner, roster)
    await poller.look(UNIT)
    [(target, text)] = sender.sent
    assert (target.conversation_id, text) == (ROOM if room == "group" else DM,
                                              "Generated reminder")
    assert len(roster.calls) == reads


@pytest.mark.parametrize("heads_up", [False, True], ids=["an answer", "a heads-up"])
async def test_a_room_that_changes_between_two_messages_hears_the_answer_at_most_once(
    scenario, heads_up, traced_spans,
):
    scenario, roster = await _world(scenario, "place")
    first = ("message_send", {"text": "First", "heads_up" if heads_up else "more": True})
    now, runner = NOW, _Turn((first, _between(lambda: _enter(roster, JOINED)), _SEND, _SEND),
                             (_SEND,))
    poller, sender, _ = _setup(scenario, runner, roster, now=lambda: now)
    await poller.look(UNIT)
    assert (sender.texts, runner.results[-2:]) == (["First"], [_HELD, _HELD])
    # One look for the turn and one for each send up to the hold. After an answer the recorded
    # outcome withholds the rest before the room is asked.
    assert len(roster.calls) == (3 if heads_up else 2)
    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("released" if heads_up else "closed", 0)
    [turn] = [span for span in traced_spans.get_finished_spans() if span.name == "proactive"]
    assert turn.attributes["nora.outcome"] == ("held" if heads_up else "closed")

    _enter(roster, (OTHER,))
    for _ in range(2):
        now += timedelta(days=1)
        await poller.look(UNIT)
    assert sender.texts == ["First", *(["Generated reminder"] if heads_up else [])]


async def test_of_two_sends_at_once_the_one_that_went_settles_the_reminder(scenario, traced_spans):
    went = asyncio.Event()

    class Sends(SinkSender):
        async def send(self, *args, **kwargs):
            went.set()
            return await super().send(*args, **kwargs)

    scenario, alone = await _world(scenario, "place")

    class JoinedBetweenTheTwoLooks(FakeRosterSource):
        async def roster(self, *, conversation_id):
            if len(self.calls) == 2:
                await went.wait()
                _enter(self, JOINED)
            return await super().roster(conversation_id=conversation_id)

    class Together(ScriptedRunner):
        async def invoke(self, **call):
            [send] = [tool._tool_func for tool in call["tools"] if tool.tool_name == "message_send"]
            self.results = await asyncio.gather(send(text="Reminder"), send(text="Reminder"))
            return await super().invoke(**call)

    runner, sender = Together(()), Sends()
    poller, _, _ = _setup(scenario, runner, JoinedBetweenTheTwoLooks(groups=alone.groups),
                          sender=sender)
    for _ in range(2):
        await poller.look(UNIT)
    assert sorted(result["status"] for result in runner.results) == ["held_for_review", "ok"]
    [claim] = await claim_rows(scenario)
    assert (sender.texts, claim["state"]) == (["Reminder"], "closed")
    [turn] = [span for span in traced_spans.get_finished_spans() if span.name == "proactive"]
    assert turn.attributes["nora.outcome"] == "closed"


async def test_a_poll_waits_as_words_do(scenario):
    class Polls(SinkSender):
        polls = 0

        async def poll(self, **_poll):
            self.polls += 1
            return SendResult(ok=True, timestamp=1)

    scenario, roster = await _world(scenario, "place")
    poll = ("poll_create", {"question": "Generated question", "options": ["one", "two"]})
    runner, sender = _Turn((_between(lambda: _enter(roster, JOINED)), poll)), Polls()
    poller, _, _ = _setup(scenario, runner, roster, sender=sender)
    await poller.look(UNIT)
    assert (runner.results[-1]["status"], sender.polls) == ("held_for_review", 0)
    await _assert_held(scenario, poller, sender)


async def test_a_room_whose_new_view_cannot_be_read_hears_nothing(scenario):
    scenario, roster = await _world(scenario)
    with contextlib.ExitStack() as broken:
        def change():
            _enter(roster, JOINED)
            broken.enter_context(refuse_count(scenario.engine, "pg_current_snapshot"))

        poller, sender, _ = _setup(scenario, _Turn((_between(change), _SEND)), roster)
        await poller.look(UNIT)
    await _assert_held(scenario, poller, sender)


async def test_a_held_turn_that_then_runs_out_of_time_counts_no_failure(scenario):
    @contextlib.asynccontextmanager
    async def out_of_time(_seconds):
        yield
        raise TimeoutError

    scenario, roster = await _world(scenario, "place")
    runner = _Turn((_between(lambda: _enter(roster, JOINED)), _SEND))
    poller, sender, _ = _setup(scenario, runner, roster, fire_timeout=out_of_time)
    await poller.look(UNIT)
    await _assert_held(scenario, poller, sender)
