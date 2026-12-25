"""Follows and comments of Nora's own, and the limits all her own acts share, through the real
tools and executor. The one who writes the public words is a stand-in here."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from nora.agent.dreamer import RegistryToolSource
from nora.app.wake_lookups import WakeLookups
from nora.config import SocialConfig
from nora.config_social_actions import SocialActionsConfig
from nora.domain.social_actions import (
    ActionFailureKind,
    ActionOutcome,
    PublicWords,
    ResolvedSocialItem,
    WriteCap,
)
from nora.memory import PassScope, ReadingRoom
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation
from nora.social.app.action_policy import TurnActionContext
from nora.testing import FakeRosterSource, FakeSocialSubjectIndex
from tests.unit.test_social_actions import (
    _IGIDS,
    _NOW,
    _PEOPLE,
    _ROOM,
    _SHOWN,
    _UNIT,
    _untouched,
    _World,
)

_ALL = {WriteCap.LIKE: 5, WriteCap.FOLLOW: 2, WriteCap.COMMENT: 1}
_TIERS = {"instagram": frozenset({1, 2, 3})}
_WORDS = "That glaze came out of the kiln like rain."


class _Writer:
    """Hands back what it was given, and keeps every argument it was called with."""

    def __init__(self, words: PublicWords) -> None:
        self.words = words
        self.asked: list[tuple[Any, ...]] = []

    async def __call__(self, *told: Any) -> PublicWords:
        self.asked.append(told)
        return self.words


def _nora(words: PublicWords | None = None, **overrides: Any) -> tuple[_World, _Writer]:
    writer = _Writer(words or PublicWords(_WORDS))
    return _World(**{
        "proactive": _ALL, "enabled_tiers": _TIERS, "public_writer": lambda: writer,
        **overrides}), writer


async def _comment(world: _World, handle: str = "graph-alice", **kwargs: Any) -> Any:
    return await world.turn(proactive=True, **kwargs)(
        "social_publish", action="comment", item_handle=handle, shown=_SHOWN)


def _sent(world: _World) -> list[tuple[WriteCap, str]]:
    return [(call[0], call[1]) for call in world.adapter.calls]


# ---- The grant ----


@pytest.mark.parametrize(("verb", "tool"), [
    (WriteCap.LIKE, "social_engage"), (WriteCap.FOLLOW, "social_relation"),
    (WriteCap.COMMENT, "social_publish"),
])
def test_each_verb_of_her_own_opens_its_own_tool_and_no_other(verb: WriteCap, tool: str) -> None:
    world, _ = _nora(proactive={verb: 1})
    tools = {"social_engage", "social_relation", "social_publish"}
    assert world.turn(proactive=True).surface.admitted & tools == {tool}
    assert "social_publish" not in world.turn("comment on this").surface.admitted
    for surface in ({"dream_adaptor": "wake"}, {"subagent_job": "job-1"}):
        assert world.turn(surface=surface).surface.admitted.isdisjoint(tools)


def test_her_own_follows_and_comments_are_off_until_switched_on() -> None:
    off = SocialActionsConfig()
    assert (off.proactive_follow_enabled, off.proactive_comment_enabled) == (False, False)
    assert (off.proactive_audience, off.proactive_comment_daily_budget) == ("members", 1)
    for refused in ({"enabled": True, "proactive_follow_enabled": True},
                    {"proactive_comment_enabled": True},
                    {"enabled": True, "proactive_audience": "everybody"}):
        with pytest.raises(ValidationError):
            SocialActionsConfig(**refused)


async def test_every_act_of_her_own_needs_a_member_with_social_reading_on() -> None:
    for subjects in (
        FakeSocialSubjectIndex(_IGIDS, units={_UNIT: frozenset({"alice"})},
                               social_off=frozenset({"alice"})),
        FakeSocialSubjectIndex(_IGIDS, units={"unit-2": frozenset({"alice"})}),
        FakeSocialSubjectIndex(_IGIDS, units={_UNIT: frozenset({"alice"})}, unavailable=True),
    ):
        world, writer = _nora(subjects=subjects, not_followed=lambda: ("alice",))
        own = world.turn(proactive=True)
        for answer in (
            await own("social_engage", action="like", item_handle="graph-alice", shown=_SHOWN),
            await own("social_relation", action="follow", person="Alice"),
            await _comment(world),
        ):
            assert answer["status"] in ("refused", "unavailable")
        assert await world.executor.members_to_follow(_UNIT) == ()
        assert _untouched(world) and writer.asked == []


async def test_social_reading_switched_off_while_the_words_were_written_sends_nothing() -> None:
    subjects = FakeSocialSubjectIndex(_IGIDS, units={_UNIT: frozenset({"alice"})})
    world, writer = _nora(subjects=subjects)

    async def switched_off_meanwhile(*told: Any) -> PublicWords:
        subjects.social_off = frozenset({"alice"})
        return await writer(*told)

    world.executor._public_writer = lambda: switched_off_meanwhile
    said = await _comment(world)
    assert (said["status"], said["reason"]) == ("refused", "proactive_member_only")
    assert len(writer.asked) == 1 and _untouched(world)


def test_her_own_comments_need_her_real_username() -> None:
    def social(**summons: str) -> SocialConfig:
        return SocialConfig.model_validate({
            "instagram": {"enabled": True, "summons": summons},
            "actions": {"enabled": True, "proactive_comment_enabled": True}})

    for unset in ({}, {"handle": "@NoraExample"}, {"handle": " "}):
        with pytest.raises(ValidationError, match="her own username"):
            social(**unset)
    assert social(handle="generated.handle").actions.proactive_comment_enabled


async def test_each_room_names_only_the_unfollowed_people_it_holds() -> None:
    """The tool takes somebody of the room it acts in, so nobody else is offered there."""
    world, _ = _nora(
        subjects=FakeSocialSubjectIndex(
            _IGIDS, units={_UNIT: frozenset({"alice", "bob", "casey"})}),
        permitted_rooms=frozenset({"one", "two"}),
        not_followed=lambda: ("alice", "bob", "casey"))
    people = Persons(
        dict(_PEOPLE), {("signal", f"account-{pid}"): pid for pid in _PEOPLE})
    rooms = {name: Conversation(
        "signal", frozenset({name}), None, primary_id=name, unit=_UNIT, proactive=True)
        for name in ("one", "two")}
    source = RegistryToolSource(
        registry=world.registry, store=None, persons=people, metrics=Metrics(),
        rosters={"signal": FakeRosterSource(groups={
            "one": (frozenset({"account-alice"}),), "two": (frozenset({"account-dana"}),)})})

    async def _rooms(_unit: str) -> dict[str, Conversation]:
        return rooms

    summary = await WakeLookups(source, _rooms).proactive_summary(
        PassScope(ReadingRoom("", "", expected_unit=_UNIT, whole_unit=True), _UNIT), _NOW)
    lines = dict(line[2:].split(": ", 1) for line in summary.splitlines()[1:])
    assert lines["one"].endswith("never tried to: Alice")
    assert "social_relation" in lines["two"] and "never tried" not in lines["two"]
    assert "Bob" not in summary and "Casey" not in summary


async def test_each_verb_has_a_daily_number_of_its_own() -> None:
    world, _ = _nora(proactive={WriteCap.LIKE: 1, WriteCap.FOLLOW: 1, WriteCap.COMMENT: 1})

    async def once_each(handle: str, person: str) -> list[str]:
        own = world.turn(proactive=True)
        return [answer.get("reason", answer["status"]) for answer in (
            await own("social_engage", action="like", item_handle=handle, shown=_SHOWN),
            await own("social_relation", action="follow", person=person),
            await _comment(world, handle))]

    assert await once_each("graph-alice", "Alice") == ["ok"] * 3
    assert await once_each("graph-bob", "Bob") == ["proactive_budget_spent"] * 3
    for tool in ("social_engage", "social_relation", "social_publish"):
        assert not await world.executor.proactive_budget_available(tool)
    world.now += timedelta(days=1)
    assert await once_each("graph-bob", "Bob") == ["ok"] * 3


# ---- Follows ----


async def test_a_follow_of_her_own_takes_a_member_by_name_and_never_a_handle() -> None:
    world, _ = _nora()

    async def relation(**args: str) -> Any:
        return await world.turn(proactive=True)("social_relation", **args)

    for refused in ({"handle": "alice.ig"}, {"handle": "stranger.ig"}, {"person": "Dana"}):
        assert (await relation(action="follow", **refused))["status"] == "refused"
    assert (await relation(action="follow", person="Nobody"))["status"] == "nothing_found"
    # Not the tool alone: the executor takes no handle from her own pass either, a member's or not.
    direct = await world.executor.relation(
        network="instagram", verb=WriteCap.FOLLOW, handle="alice.ig",
        ctx=TurnActionContext("", _UNIT, _ROOM, "proactive", "pass-1"))
    assert direct.reason == "proactive_member_only"
    for verb in ("unfollow", "approve_request", "reject_request", "list_requests"):
        assert (await relation(action=verb, person="Alice"))["status"] != "ok"
    assert _untouched(world) and world.adapter.list_requests_calls == []

    done = await relation(action="follow", person="Alice")
    assert done["status"] == "ok" and "without a message" in done["note"]
    assert _sent(world) == [(WriteCap.FOLLOW, "account:1001")]


async def test_she_never_follows_again_whom_somebody_had_her_unfollow() -> None:
    world, _ = _nora(not_followed=lambda: ("alice", "bob", "dana"))
    assert await world.executor.members_to_follow(_UNIT) == ("alice", "bob")
    await world.turn(proactive=True)("social_relation", action="follow", person="Alice")
    asked = await world.turn("unfollow Alice").relation("unfollow", person="Alice")
    assert asked["status"] == "ok"
    world.now += timedelta(days=30)
    assert await world.executor.members_to_follow(_UNIT) == ("bob",)
    again = await world.turn(proactive=True)("social_relation", action="follow", person="Alice")
    assert again["reason"] == "proactive_done_before"
    assert [verb for verb, _ in _sent(world)] == [WriteCap.FOLLOW, WriteCap.UNFOLLOW]


# ---- Comments ----


async def test_a_comment_is_written_by_somebody_told_nothing_but_the_post() -> None:
    world, writer = _nora()
    done = await _comment(world)
    assert (done["status"], done["comment"]) == ("ok", _WORDS)
    assert writer.asked == [("ALICE1",)]
    assert _sent(world) == [(WriteCap.COMMENT, "post:ALICE1")]
    assert world.adapter.said == {"post:ALICE1": _WORDS}
    [[outcome]] = world.acts.outcomes.values()
    assert (outcome.verdict, outcome.result["words"]) == ("done", _WORDS)
    # The tool has no room for words of the pass that remembers.
    schema = world.turn(proactive=True).tools["social_publish"].tool_spec["inputSchema"]["json"]
    assert set(schema["properties"]) == {"action", "item_handle"}


@pytest.mark.parametrize("ended", [None, ActionFailureKind.TIMEOUT, ActionFailureKind.REFUSED],
                         ids=["done", "uncertain", "failed"])
async def test_a_post_gets_one_comment_of_hers_however_it_ended(
    ended: ActionFailureKind | None,
) -> None:
    world, writer = _nora()
    if ended is not None:
        world.adapter.scripted_outcomes[(WriteCap.COMMENT, "post:ALICE1")] = ActionOutcome(
            ok=False, failure=ended, detail="generated")
    first = await _comment(world)
    assert (first["status"] == "ok") is (ended is None)
    world.now += timedelta(days=2)
    assert (await _comment(world))["reason"] == "proactive_done_before"
    assert len(writer.asked) == len(world.adapter.calls) == 1


@pytest.mark.parametrize(("missing", "answer"), [
    ("silent", ("nothing_found", "stayed_silent")), ("unwritten", ("unavailable", "unwritten"))])
async def test_without_words_nothing_is_posted_and_no_act_is_kept(
    missing: Any, answer: tuple[str, str],
) -> None:
    world, writer = _nora(PublicWords(missing=missing))
    said = await _comment(world)
    assert (said["status"], said["reason"]) == answer and "end now" in said["note"]
    assert len(writer.asked) == 1 and _untouched(world)


async def test_no_comment_goes_under_a_story_or_a_post_that_is_no_members() -> None:
    world, writer = _nora()
    world.items.items[(_UNIT, "graph-bob")] = ResolvedSocialItem(
        "instagram", "story:64_2002", "bob", expires_at=_NOW + timedelta(hours=1))
    assert (await _comment(world, "graph-bob"))["reason"] == "unsupported"
    assert (await _comment(world, "graph-dana"))["reason"] == "proactive_member_only"
    assert (await _comment(world, "graph-far"))["status"] == "nothing_found"
    world.adapter.halted = True
    assert (await _comment(world))["reason"] == "account_halted"
    assert writer.asked == [] and _untouched(world)
