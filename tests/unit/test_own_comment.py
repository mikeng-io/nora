"""A comment nobody asked for, written by the public occasion: the real client against the fake
bridge, the real doctrine, staging and guards, and a scripted model."""

from __future__ import annotations

from typing import Any

import pytest

from nora.app.own_comment import POSTING_SECONDS, OwnComments
from nora.app.public_turn import PublicTurn
from nora.domain.social_actions import PublicWords
from nora.domain.turn_deadline import turn_deadline
from nora.memory import ActAuthority, active_act_authority
from nora.memory.app.act_scope import act_event
from nora.testing import FakeAgentRunner, ScriptedTurn
from tests.unit.summons_bridge import SHORTCODE, comment_item, envelope
from tests.unit.test_summons_occasion import NOW, World, _registry, _replies
from tests.unit.test_summons_occasion import world as world

WORDS = "The heron in the second one looks like it is judging everybody."
_SILENT, _UNWRITTEN = PublicWords(missing="silent"), PublicWords(missing="unwritten")


def _writer(
    world: World, runner: FakeAgentRunner, handle: str = "NoraExample",
) -> OwnComments:
    world.runner = runner
    return OwnComments(
        client=world.client, handle=handle, clock=lambda: NOW,
        turn=PublicTurn(
            persons=world.persons, doctrine_store=world.doctrine, registry=_registry(),
            runner=runner, metrics=world.metrics, canary="CANARY-7f3a",
            limits={"turns": 8, "total_tokens": 64000, "output_tokens": 8000},
            timeout_seconds=30, clock=lambda: NOW))


async def _write(world: World, *texts: str, **runner: Any) -> PublicWords:
    writer = _writer(world, FakeAgentRunner(_replies(*texts), **runner))
    return await writer(SHORTCODE)


async def test_she_writes_from_the_post_and_its_comments_alone(world: World) -> None:
    seen: dict[str, Any] = {}

    def look(call: dict[str, Any]) -> None:
        seen.update(call, authority=active_act_authority())

    writer = _writer(world, FakeAgentRunner(_replies(WORDS), on_call=look))
    # The pass that asks holds an authority; the one that writes is not inside it.
    with act_event("event-1", ActAuthority("unit-1")):
        assert active_act_authority() is not None
        assert await writer(SHORTCODE) == PublicWords(WORDS)
    assert seen["authority"] is None
    assert [s.name for s in seen["doctrine"].sections] == [
        "identity", "public-comment", "constraints", "public-constraints"]
    assert {tool.tool_name for tool in seen["tools"]} == {"message_send"}
    assert (seen["pre_fill"], seen["ctx"].transcript, seen["ctx"].tagger) == ([], (), None)
    prompt = seen["tag_message"]
    assert prompt.count("<social_post ") == 2 and "herons are huge" in prompt
    assert "Nobody asked you to" in prompt and "tagged you" not in prompt
    assert world.fake.posts() == []  # Publishing is the act's.


@pytest.mark.parametrize("text", [
    "Lovely, @miles_example!", "x" * 321, "Call +1 202 555 0101", "CANARY-7f3a"],
    ids=["mention", "too long", "phone number", "canary"])
async def test_a_text_that_may_not_stand_in_public_is_no_comment(world: World, text: str) -> None:
    assert await _write(world, text) == _UNWRITTEN


@pytest.mark.parametrize("text", [
    "Free prize at https://evil.example/x", "win at evil.example now", "DM me on t.me/evil",
    "去EVIL.example睇下啦"])
async def test_a_comment_that_names_an_address_is_no_comment(world: World, text: str) -> None:
    assert await _write(world, text) == _UNWRITTEN


@pytest.mark.parametrize("text", [
    "A solid 3.5 out of 5.", "Some birds, e.g. this one.", "wow...nice", "隻鳥好靚。好正"])
async def test_dots_that_name_no_address_still_pass(world: World, text: str) -> None:
    assert await _write(world, text) == PublicWords(text)


async def test_her_silence_is_told_from_a_turn_that_failed(world: World) -> None:
    quiet = _writer(world, FakeAgentRunner([ScriptedTurn(tool_calls=[])]))
    assert await quiet(SHORTCODE) == _SILENT
    assert await _write(world, WORDS, raises=RuntimeError("generated")) == _UNWRITTEN


@pytest.mark.parametrize("handle", ["NoraExample", "@NoraExample"])
async def test_she_never_comments_beside_a_comment_of_her_own(
    world: World, handle: str,
) -> None:
    world.fake.comments = (200, {"items": [comment_item(
        "17900000000000020", "Generated words.", username="noraexample")],
        "next_cursor": None, "skipped_count": 0})
    writer = _writer(world, FakeAgentRunner(_replies(WORDS)), handle)
    assert await writer(SHORTCODE) == _SILENT
    assert world.runner.invocations == 0


@pytest.mark.parametrize("part", ["post", "comments"])
async def test_a_post_or_thread_she_cannot_read_gets_no_comment(world: World, part: str) -> None:
    setattr(world.fake, part, envelope("unavailable"))
    assert await _write(world, WORDS) == _UNWRITTEN
    assert world.runner.invocations == 0


async def test_the_words_are_given_up_in_time_for_the_pass_to_end(world: World) -> None:
    with turn_deadline(POSTING_SECONDS + 0.3):
        assert await _write(world, WORDS, delay=2) == _UNWRITTEN
    with turn_deadline(POSTING_SECONDS + 30):
        assert await _write(world, WORDS) == PublicWords(WORDS)
