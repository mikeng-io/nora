"""The room of a due reminder changes while the reminder is being written: the room is looked at
once more before the words leave, by the rule that let them be written."""

import contextlib
from datetime import timedelta
from types import SimpleNamespace

import pytest

from nora.agent.whereis import Circle
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, message
from nora.domain.ports import SendResult
from nora.infra.sql.cognitive_graph_schema import NORA_ACT
from nora.infra.sql.schema import MESSAGES
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_proactive_claims import claim_rows, seed_due
from tests.infra.test_proactive_pass import _SEND, NOW, ScriptedRunner, _group_with_roster, setup
from tests.infra.test_retrieval_scope import DM, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import refuse_count
from tests.unit.test_cognition_observability import traced_spans as traced_spans

STRANGER = "generated-stranger"
JOINED = (OTHER, STRANGER)
#: What only OTHER may be shown in this room.
HIDDEN = {"other-room": message(f"signal:{OTHER_ROOM}"),
          "place": LineageEntry(PRESENCE, OTHER, None)}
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
            step()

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
    circle = Circle("fixture-circle", frozenset({OTHER}))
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


@pytest.mark.parametrize(("members", "asks", "waits"), [
    pytest.param(JOINED, False, False, id="joined, and all of it is the room's own"),
    pytest.param(JOINED, True, True, id="joined after a tool answered for who was here"),
    pytest.param((), False, True, id="nobody listed"),
    pytest.param(None, False, True, id="members unread"),
])
async def test_what_everybody_in_the_room_may_hear_waits_only_when_who_hears_it_is_not_known(
    scenario, members, asks, waits,
):
    scenario, roster = await _world(scenario)
    looked = (("member_list", {}),) if asks else ()
    runner = _Turn((*looked, _between(lambda: _enter(roster, members)), _SEND))
    poller, sender, _ = _setup(scenario, runner, roster)
    await poller.look(UNIT)
    if waits:
        await _assert_held(scenario, poller, sender)
    else:
        assert sender.texts == ["Generated reminder"]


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
