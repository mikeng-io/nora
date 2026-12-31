"""People of an invented story answer what Nora wrote: when, how often, and in which part."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.outcome import ERROR, PASS
from evals.runner_cli import _offline_reflection_stub
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.subject import story_play
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.story_readback import called_forth, require_as_played
from nora.subject.story_unit import address
from tests.integration.subject.eval_runner_support import GeneratedModel, evidence_run
from tests.integration.subject.test_story_play import (
    _cases,
    _considered,
    _offered,
    _runner,
    _shown,
)
from tests.integration.subject.test_story_play import _credentials as _credentials
from tests.integration.subject.test_story_play import empty as empty

_MINUTE = 60_000


def _reply(identifier, words, *, room="table", minutes=5, text="somebody will look", **when):
    return {"id": identifier, "room": room, "who": "lou", "words": words,
            "after_minutes": minutes, "text": text,
            **{key: f"2026-11-20T{at}+08:00" for key, at in when.items()}}


def _ms(at):
    return int(datetime.fromisoformat(f"2026-11-20T{at}+08:00").timestamp() * 1000)


def _replied(part):
    return [row["id"] for row in part["replies"]]


async def _parts(runner, evidence, *cases):
    for case in cases:
        trial = await runner.run(case)
        assert trial.verdict == PASS, trial.error
    return [row for row in read_events(evidence.path) if row["kind"] == "story.lived"]


#: The stub answers every private message with «Nothing to write.», and so each reply to that too.
_CHAIN = [
    _reply("first", [["NOTHING", "沒有"], ["to write"]], room="dm_lou"),
    _reply("again", [["nothing"]], room="dm_lou", **{"from": "10:06:00"}),
    _reply("neither", [["nothing"], ["rain", "雨"]], room="dm_lou"),
    # She answers m4 at 11:41, and what she wrote then is answered after the cut of 11:50.
    _reply("later", [["nothing"]], minutes=12, **{"until": "11:50:00"}),
    _reply("tried", [["nothing"]], minutes=2, **{"from": "11:50:00"}),
]


async def test_each_reply_is_said_once_in_a_life_and_in_the_part_its_time_is_in(
    empty, clean_pg_url, tmp_path, example_config_path,
):
    story, (lived, tried) = _cases(tmp_path, replies=_CHAIN)
    runner = _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                     example_config_path)
    with evidence_run(tmp_path) as evidence:
        live, *tries = await _parts(runner, evidence, lived, tried, tried)

    assert _replied(live) == ["first", "again"]
    assert [_replied(part) for part in tries] == [["tried", "later"]] * 2
    private = [row for row in live["sent"] if row["room"] == "dm_lou"]
    assert len(private) == 3  # to the story's own message, and to each reply
    for reply, asked, answer in zip(live["replies"], private, private[1:], strict=False):
        assert reply["to"] == {"at_ms": asked["at_ms"], "text": asked["text"]}
        assert reply["at_ms"] == asked["at_ms"] + 5 * _MINUTE
        assert reply["at_ms"] <= answer["at_ms"] < reply["at_ms"] + _MINUTE
    assert all(part["replies"][1]["to"]["at_ms"] < _ms("11:50:00") for part in tries)


async def test_what_she_writes_unasked_is_answered_in_the_middle_of_a_quiet_time(
    empty, clean_pg_url, tmp_path, example_config_path,
):
    """She writes at 12:00 by a plan she made before the cut. Nobody else speaks until 12:20."""
    def and_one_more(events):
        return [*events.values(), {**events["m1"], "id": "m6", "text": "there",
                                   "at": "2026-11-20T12:20:00+08:00"}]

    story, (lived, tried) = _cases(tmp_path, events=and_one_more, replies=[
        _reply("looks", [["rain"]], text="Nora, I will look")])
    planned = []

    async def model(request):
        body = await request.json()
        shown, tools = _shown(body), _offered(body)
        if "<changes" in shown and "message_send, poll_create" in shown and not planned:
            [room] = re.findall(r"(room:\w+): message_send, poll_create", shown)
            planned.append(GeneratedModel(first_tool=("graph_commit", {"operations": [{
                "op": "open", "form": "achieve", "content": "Tell them of the weather.",
                "delivery": "choose_moment", "owner": "nora", "owed_to": "kai",
                "trigger": {"kind": "time", "at": "2026-11-20T12:00+08:00"},
                "condition": {"form": "act_event", "value": {"own_delivery": True}},
                "rooms": [room], "citations": [re.search(r'cite=\\"(\w+)\\"', shown)[1]]}]})))
            return await planned[0](request)
        if "Tell them of the weather." in shown and "message_send" in tools and (
                "is it going to rain" not in _considered(body) and "will look" not in shown):
            return await GeneratedModel(reply="", first_tool=(
                "message_send", {"text": "Rain from three."}))(request)
        return await _offline_reflection_stub(request)

    runner = _runner(tmp_path, story, clean_pg_url, empty, model, example_config_path)
    with evidence_run(tmp_path) as evidence:
        live, part = await _parts(runner, evidence, lived, tried)

    assert len(live["plans"]) == 1 and live["replies"] == []
    [reply] = part["replies"]
    _, unasked, answer = part["sent"][:3]
    assert unasked["text"] == "Rain from three."
    assert reply["at_ms"] == unasked["at_ms"] + 5 * _MINUTE < _ms("12:10:00")
    assert reply["at_ms"] <= answer["at_ms"] < reply["at_ms"] + _MINUTE


async def test_a_reply_is_heard_while_she_is_still_answering(monkeypatch):
    """She wrote early in a long turn: the reply does not wait for the turn's end."""
    monkeypatch.setattr(story_play, "_LISTEN_SECONDS", 0.01)
    now = datetime.now(UTC)
    reply = SimpleNamespace(at=now)
    looks = iter([None, None])

    async def due(before):
        return next(looks, reply)

    turn = asyncio.create_task(asyncio.Event().wait())
    player = object.__new__(story_play.StoryPlayer)
    player._story, player._tally = SimpleNamespace(replies=("one",)), story_play._Tally()
    player._answering, player._clock, player._due = {turn}, lambda: now, due
    try:
        async with asyncio.timeout(5):
            assert await player._settle(now + timedelta(hours=1), ends=False) is reply
        assert not turn.done()
    finally:
        turn.cancel()


async def test_people_do_not_answer_for_ever(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    monkeypatch.setattr(story_play, "_MOST_REPLIES", 1)
    story, (lived, _) = _cases(tmp_path, replies=_CHAIN)
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)
    assert trial.verdict == ERROR and "more than 1 replies in one part" in (trial.error or "")


async def _nobody(self, before):
    return None


async def test_a_reply_that_was_due_and_never_said_is_an_error(
    empty, clean_pg_url, tmp_path, example_config_path, monkeypatch,
):
    monkeypatch.setattr(story_play.StoryPlayer, "_due", _nobody)
    story, (lived, _) = _cases(tmp_path, replies=_CHAIN)
    with evidence_run(tmp_path):
        trial = await _runner(tmp_path, story, clean_pg_url, empty, _offline_reflection_stub,
                              example_config_path).run(lived)
    assert trial.verdict == ERROR and "is not what was played" in (trial.error or "")


@pytest.fixture
async def record(clean_pg_url, tmp_path):
    """The sample with these replies, and a hand that writes into its group on record."""
    engine = create_sql_engine(clean_pg_url)

    def tell(*replies):
        story, _ = _cases(tmp_path, replies=list(replies))
        platform, room = address(story, story.rooms["table"])

        async def write(at, text, *, status="sent", who=None):
            async with engine.begin() as conn:
                await conn.execute(sa.insert(MESSAGES).values(
                    platform=platform, conversation_id=room, conversation_type="group",
                    sender_id=who or "nora", ts=_ms(at), body=text, is_nora=int(who is None),
                    delivery_status=status, person_id=who))

        return story, write

    yield engine, tell
    await engine.dispose()


async def _called(engine, story, until="23:59:00"):
    return [(one.event.id, one.event.stamp_ms, one.to_text) for one in await called_forth(
        engine, story, since_ms=_ms("00:00:00"), until_ms=_ms(until))]


@pytest.mark.parametrize("status", ["pending", "failed", "uncertain", "withheld"])
async def test_only_what_she_really_sent_is_answered(record, status):
    engine, tell = record
    story, write = tell(_reply("looks", [["rain"]]))
    await write("12:00:00", "Rain", status=status)
    await write("12:01:00", "rain", who="kai")
    await write("12:02:00", "RAIN again")
    assert await _called(engine, story) == [("looks", _ms("12:07:00"), "RAIN again")]


async def test_the_first_that_fits_in_the_span_calls_each_reply_forth_once(record):
    engine, tell = record
    story, write = tell(
        _reply("looks", [["rain", "落雨"], ["Three", "三點"]]),
        _reply("knows", [["落雨"]]),  # at the same time in the same room
        _reply("late", [["雨"]], **{"from": "12:10:00"}),
        _reply("early", [["雨"]], until="12:10:00", minutes=1),
        _reply("never", [["雨"]], until="12:00:00"),
        _reply("elsewhere", [["雨"]], room="dm_lou"))
    first, second = "三點會落雨呀", "又落雨, 三點"
    await write("12:00:00", first)
    await write("12:10:00", second)
    assert await _called(engine, story) == [
        ("early", _ms("12:01:00"), first), ("looks", _ms("12:05:00"), first),
        ("knows", _ms("12:05:00") + 1, first), ("late", _ms("12:15:00"), second)]


async def test_a_reply_due_at_the_very_end_is_of_the_next_part(record):
    engine, tell = record
    story, write = tell(_reply("looks", [["rain"]]))
    story = replace(story, events=())
    await write("12:00:00", "Rain")
    assert await _called(engine, story, until="12:05:00") == []
    await require_as_played(engine, story, _ms("12:05:00"))
    with pytest.raises(EvidenceError, match="is not what was played"):
        await require_as_played(engine, story, _ms("12:05:00") + 1)
