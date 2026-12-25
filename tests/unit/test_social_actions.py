"""Social act authority, occasions and the act envelope, through registry-built tools."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.surface import ToolScope
from nora.config_social_actions import SocialActionsConfig
from nora.domain.lineage import RoomFacts
from nora.domain.models import (
    MENTION_PLACEHOLDER,
    NormalizedMessage,
    PersonRef,
    TranscriptRow,
)
from nora.domain.social_actions import (
    TIER2_MUTATIVE_CAPS,
    ActionFailureKind,
    ActionOutcome,
    PendingFollowRequest,
    ResolvedSocialItem,
    WriteCap,
)
from nora.memory import ActAuthority, ActEnvelope, PassContext, act_pass
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.adapters.retrieval_load import _content
from nora.memory.domain.retrieval import RetrievedRow
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.social.app.action_commands import commands
from nora.social.app.action_policy import ResolvedTarget, TurnActionContext
from nora.social.app.actions import SocialActionExecutor
from nora.testing import (
    FakeInstagramAccountLookup,
    FakeRecordedSocialItems,
    FakeRosterSource,
    FakeSocialActionAdapter,
    FakeSocialSubjectIndex,
    InMemoryActStore,
)

_SECRET = b"unit-test-signing-secret-32bytes"
_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_ROOM, _UNIT, _SELF = "room-1", "unit-1", "nora-account"
_IGIDS = {"alice": "1001", "bob": "2002", "casey": "3003", "dana": "4004"}
_PEOPLE = {pid: PersonRef(pid, pid.title()) for pid in _IGIDS}
_LINK = "https://www.instagram.com/p/ALICE1/"
_OTHER_LINK = "https://www.instagram.com/p/BOB2/"


class _World:
    """One deployment: the real registry, room, executor and envelope over the port fakes.

    `casey` asks. `dana` is in the room but listed only in another unit.
    """

    def __init__(self, **overrides: Any) -> None:
        self.now = _NOW
        self.metrics = Metrics()
        self.adapter = FakeSocialActionAdapter(
            signing_secret=_SECRET, clock=lambda: self.now.timestamp())
        self.acts = InMemoryActStore(clock=lambda: self.now)
        self.envelope = ActEnvelope(self.acts)
        self.items = FakeRecordedSocialItems({
            (_UNIT, "graph-alice"): ResolvedSocialItem("instagram", "post:ALICE1", "alice"),
            (_UNIT, "graph-bob"): ResolvedSocialItem("instagram", "post:BOB2", "bob"),
            (_UNIT, "graph-dana"): ResolvedSocialItem("instagram", "post:DANA3", "dana"),
            ("unit-2", "graph-far"): ResolvedSocialItem("instagram", "post:FAR4", "alice"),
            **{(_UNIT, f"graph-{who}-story"): ResolvedSocialItem(
                "instagram", f"story:64_{igid}", who, expires_at=_NOW + timedelta(hours=1))
               for who, igid in (("alice", "1001"), ("dana", "4004"))},
        })
        self.passes = 0
        self.executor = SocialActionExecutor(**{
            "adapters": {"instagram": self.adapter},
            "subjects": FakeSocialSubjectIndex(_IGIDS, units={
                _UNIT: frozenset({"alice", "bob", "casey"}), "unit-2": frozenset({"dana"}),
            }),
            "accounts": FakeInstagramAccountLookup(
                {"alice.ig": "1001", "bob.ig": "2002", "dana.ig": "4004", "stranger.ig": "9009"}),
            "envelope": self.envelope,
            "signing_secret": _SECRET,
            "enabled_tiers": {"instagram": frozenset({1, 2})},
            "permitted_rooms": frozenset({_ROOM}),
            "permitted_callers": frozenset({"casey", "bob"}),
            "recorded_items": self.items,
            "clock": lambda: self.now,
            "metrics": self.metrics,
            **overrides,
        })
        self.registry = ToolRegistry(social_actions=self.executor)

    def turn(self, text: str = "", **kwargs: Any) -> _Turn:
        self.passes += 1
        return _Turn(self, text, f"pass-{self.passes}", **kwargs)


class _Turn:
    """One pass and the tools the registry built for it."""

    def __init__(
        self, world: _World, text: str, pass_id: str, *, caller: str = "casey",
        room: str = _ROOM, proactive: bool = False, mentions: frozenset[str] = frozenset(),
        surface: dict[str, Any] | None = None,
    ) -> None:
        self.world = world
        people = Persons(dict(_PEOPLE), {("signal", f"account-{pid}"): pid for pid in _PEOPLE})
        roster = FakeRosterSource(groups={
            room: tuple(frozenset({f"account-{pid}"}) for pid in (*_PEOPLE, "unknown")),
        })
        full = f"signal:{room}"
        self.authority = ActAuthority(_UNIT, caller, None, full, PassContext(
            _UNIT, full, False, "proactive" if proactive else "called", "engagement", pass_id,
            "trace", "model", "code", "instruction", "skill", "config", "identity", "policy",
        ))
        self.surface = world.registry.surface(
            store=None, conversation_id=room, conversation_type="group", persons=people,
            deliverer=None, metrics=world.metrics,
            room=Room(
                platform="signal", conversation_id=room, roster_source=roster, persons=people,
                tagger=None if proactive else _PEOPLE.get(caller), self_ids={_SELF},
            ),
            question=text, supplied_unit=_UNIT, fire_turn=proactive,
            message=NormalizedMessage(
                "signal", room, "group", f"account-{caller}", None, 1, text, {},
                mentions=mentions,
            ),
            **(surface or {}),
        )
        self.tools = {tool.tool_name: tool for tool in self.surface.tools}

    async def __call__(self, tool: str, *, shown: frozenset[str] = frozenset(), **args: Any) -> Any:
        with act_pass(self.authority, self.world.envelope, shown=shown):
            return await self.tools[tool](**args)

    async def engage(self, action: str, **args: Any) -> Any:
        return await self("social_engage", action=action, **args)

    async def relation(self, action: str, **args: Any) -> Any:
        return await self("social_relation", action=action, **args)


def _untouched(world: _World) -> bool:
    return world.adapter.calls == [] and world.acts.acts == {}


# ---- A like on a post the caller named ----


@pytest.mark.parametrize("text", [
    f"like {_LINK}", f"{_LINK} like this", f"唔該讚好 {_LINK}",
    f"{_LINK}?igsh=MzRlODBiNWFlZA== 呢個靚",
    f"go like {_LINK} for me, it is lovely.",
])
async def test_a_post_the_caller_named_is_liked_without_being_asked_again(text: str) -> None:
    world = _World()
    done = await world.turn(text).engage("like", link=_LINK)
    assert done["status"] == "ok"
    assert [(call[0], call[1]) for call in world.adapter.calls] == [(WriteCap.LIKE, "post:ALICE1")]


async def test_a_link_the_caller_sent_before_counts_and_nobody_elses_does() -> None:
    def row(body: str, person: str, *, is_nora: bool = False) -> TranscriptRow:
        return TranscriptRow(1, f"account-{person}", None, 1, body, is_nora, "sent", None,
                             person_id=person)

    world = _World()
    turn = world.turn("like it", surface={"transcript": (
        row(_LINK, "casey"), row(_OTHER_LINK, "bob"), row(_OTHER_LINK, "casey", is_nora=True),
        row(f"[Instagram post {_OTHER_LINK} — like {_OTHER_LINK}]", "casey"),
        row(f"look [forwarded message] {_OTHER_LINK} like it", "casey"),
    )})
    other = await turn.engage("like", link=_OTHER_LINK)
    assert (other["status"], other["reason"]) == ("refused", "untrusted_target")
    assert _untouched(world)
    assert (await turn.engage("like", link=_LINK))["status"] == "ok"


@pytest.mark.parametrize(("platform", "recorded"), [
    ("signal", (_UNIT, f"signal:{_ROOM}")), (None, (None, None)),
])
async def test_an_act_outside_a_pass_names_its_full_room_or_neither_room_nor_unit(
    platform: str | None, recorded: tuple[str | None, str | None],
) -> None:
    world = _World()
    ctx = TurnActionContext(
        caller_id="casey", unit_id=_UNIT, room_id=_ROOM, occasion="called",
        pass_id="message-1",  # noqa: S106
        user_message_text=f"like {_LINK}", mentions_nora=True, platform=platform,
    )
    done = await world.executor.engage(network="instagram", verb=WriteCap.LIKE, ctx=ctx,
                                       link=_LINK)
    assert done.status == "ok"
    (act,) = world.acts.acts.values()
    assert (act.authority.unit, act.authority.room) == recorded


@pytest.mark.parametrize(("text", "action", "person"), [
    ("Follow Alice, not Bob", "follow", "Bob"),
    ("Follow Alice, not Bob", "follow", "Alice"),
    ("Don't approve Alice's request", "approve_request", "Alice"),
    ("approve Alice's request", "reject_request", "Alice"),
    ("approve Alice's request", "approve_request", "Bob"),
    ("who should I follow, Alice?", "follow", "Alice"),
    ("唔好 follow Alice", "follow", "Alice"),
])
async def test_a_relation_command_binds_its_verb_and_person(
    text: str, action: str, person: str,
) -> None:
    world = _World()
    answer = await world.turn(text).relation(action, person=person)
    assert (answer["status"], answer["reason"]) == ("refused", "confirmation_required")
    assert _untouched(world)


@pytest.mark.parametrize(("text", "action", "target"), [
    ("Follow Alice", "follow", {"person": "Alice"}),
    ("approve Alice's request", "approve_request", {"person": "Alice"}),
    ("follow @alice.ig", "follow", {"handle": "alice.ig"}),
])
async def test_a_direct_relation_command_on_a_member_runs(
    text: str, action: str, target: dict[str, str],
) -> None:
    world = _World()
    assert (await world.turn(text).relation(action, **target))["status"] == "ok"
    assert [call[1] for call in world.adapter.calls] == ["account:1001"]


async def test_a_name_with_a_negation_attached_follows_nobody() -> None:
    world = _World()
    answer = await world.turn("Nora唔好 follow Alice").relation("follow", person="Alice")
    assert (answer["status"], answer["reason"]) == ("refused", "confirmation_required")
    assert _untouched(world)


async def test_a_target_the_caller_never_named_is_refused_without_a_confirmation() -> None:
    """A link or handle read from a caption cannot even be put to the caller to confirm."""
    world = _World()
    turn = world.turn(f"like {_LINK}")
    like = await turn.engage("like", link=_OTHER_LINK)
    follow = await turn.relation("follow", handle="stranger.ig")
    for answer in (like, follow):
        assert (answer["status"], answer["reason"]) == ("refused", "untrusted_target")
        assert "confirmation_id" not in answer
    assert _untouched(world)


@pytest.mark.parametrize("link", [
    "https://bit.ly/ig-post-123", "https://ig.me/p/ALICE1/",
    "https://l.instagram.com/?u=https%3A%2F%2Fwww.instagram.com%2Fp%2FALICE1%2F",
    f"{_LINK}?redirect=https://evil.example/",
])
async def test_a_shortened_or_redirecting_link_is_refused(link: str) -> None:
    world = _World()
    answer = await world.turn(f"like {link}").engage("like", link=link)
    assert (answer["status"], answer["reason"]) == ("refused", "redirect_or_shortener")
    assert _untouched(world)


@pytest.mark.parametrize("verb", sorted(TIER2_MUTATIVE_CAPS))
def test_no_verb_is_commanded_by_its_own_negation(verb: WriteCap) -> None:
    """Every verb's grammar, so a new word cannot open one the tool tests do not name."""
    word, named = verb.value.removesuffix("_request"), "@alice.ig"
    target = ResolvedTarget("account:1001", "user_explicit", handle="alice.ig")
    assert commands(f"{word} {named}", verb, target)
    for negated in (f"don't {word} {named}", f"唔好{word} {named}", f"do not {word} {named}"):
        assert not commands(negated, verb, target)


# ---- Confirmations ----


async def _asked(world: _World, **kwargs: Any) -> dict[str, Any]:
    answer = await world.turn("what about @stranger.ig", **kwargs).relation(
        "follow", handle="stranger.ig")
    assert answer["reason"] == "confirmation_required"
    return answer


async def test_a_confirmation_runs_the_confirmed_act_once() -> None:
    world = _World()
    asked = await _asked(world)
    code, words = asked["confirmation_id"], asked["ask_them_to_send"]
    done = await world.turn(words).relation("follow", confirmation_id=code)
    assert done["status"] == "ok"
    assert [(call[0], call[1]) for call in world.adapter.calls] == [
        (WriteCap.FOLLOW, "account:9009")]
    again = await world.turn(words).relation("follow", confirmation_id=code)
    assert (again["status"], again["reason"]) == ("refused", "confirmation_invalid")
    assert len(world.adapter.calls) == 1


@pytest.mark.parametrize(("prefix", "mentions"), [
    ("@bob yes ", frozenset({"account-bob"})),
    (f"{MENTION_PLACEHOLDER} yes ", frozenset({"account-bob"})),
    (f"{MENTION_PLACEHOLDER} ", frozenset({_SELF, "account-bob"})),
    ("", frozenset({"account-bob"})),
    ("@bob yes ", frozenset()),
    ("@norah ", frozenset()),
])
async def test_a_confirmation_addressed_to_somebody_else_is_refused(
    prefix: str, mentions: frozenset[str],
) -> None:
    world = _World()
    asked = await _asked(world)
    code, words = asked["confirmation_id"], asked["ask_them_to_send"]
    answer = await world.turn(prefix + words, mentions=mentions).relation(
        "follow", confirmation_id=code)
    assert (answer["status"], answer["reason"]) == ("refused", "confirmation_invalid")
    assert _untouched(world)
    # The code is still good when it is said to her.
    said = world.turn(f"{MENTION_PLACEHOLDER} yes {words}", mentions=frozenset({_SELF}))
    assert (await said.relation("follow", confirmation_id=code))["status"] == "ok"


async def test_two_concurrent_uses_of_one_confirmation_run_it_once() -> None:
    world = _World()
    asked = await _asked(world)
    code, words = asked["confirmation_id"], asked["ask_them_to_send"]
    answers = await asyncio.gather(*(
        world.turn(words).relation("follow", confirmation_id=code) for _ in range(2)
    ))
    assert sorted(answer["status"] for answer in answers) == ["ok", "refused"]
    assert len(world.adapter.calls) == 1


async def test_the_model_cannot_confirm_in_the_turn_that_asked() -> None:
    world = _World()
    turn = world.turn("what about @stranger.ig")
    asked = await turn.relation("follow", handle="stranger.ig")
    answer = await turn.relation(
        "follow", handle="stranger.ig", confirmation_id=asked["confirmation_id"])
    assert answer["reason"] == "confirmation_invalid"
    assert _untouched(world)


@pytest.mark.parametrize("change", [
    "unsaid", "caller", "room", "verb", "target", "expired", "unknown", "negated",
])
async def test_a_confirmation_is_bound_to_what_was_asked(change: str) -> None:
    world = _World(permitted_rooms=frozenset({_ROOM, "room-2"}))
    asked = await _asked(world)
    code, words = asked["confirmation_id"], asked["ask_them_to_send"]
    turn: dict[str, Any] = {}
    action, args = "follow", {"confirmation_id": code}
    if change == "unsaid":
        words = "ok what else is new"
    elif change == "caller":
        turn["caller"] = "bob"
    elif change == "room":
        turn["room"] = "room-2"
    elif change == "verb":
        action = "unfollow"
    elif change == "target":
        args["handle"] = "alice.ig"
    elif change == "expired":
        world.now += timedelta(minutes=16)
    elif change == "unknown":
        args["confirmation_id"] = "ZZZZZZ"
    else:
        words = f"don't {words}"
    answer = await world.turn(words, **turn).relation(action, **args)
    assert (answer["status"], answer["reason"]) == ("refused", "confirmation_invalid")
    assert _untouched(world)


async def test_confirming_without_the_id_does_not_match_a_pending_one() -> None:
    world = _World()
    asked = await _asked(world)
    answer = await world.turn(asked["ask_them_to_send"]).relation(
        "follow", handle="stranger.ig")
    assert answer["status"] == "refused"
    assert _untouched(world)


# ---- Whose account it is ----


async def test_a_member_of_another_unit_is_not_a_member_here() -> None:
    """`dana` stands in this room but only another unit lists them."""
    world = _World()
    by_name = await world.turn("follow Dana").relation("follow", person="Dana")
    assert (by_name["status"], by_name["reason"]) == ("refused", "untrusted_target")
    by_handle = await world.turn("follow @dana.ig").relation("follow", handle="dana.ig")
    assert by_handle["reason"] == "confirmation_required"
    assert _untouched(world)


# ---- Grants ----


_TOOLS = {"social_engage", "social_relation"}


def test_a_permitted_caller_in_a_permitted_room_holds_both_tools() -> None:
    assert _World().turn().surface.admitted >= _TOOLS


@pytest.mark.parametrize("overrides", [
    {"permitted_rooms": frozenset()},
    {"permitted_callers": frozenset()},
    {"permitted_rooms": frozenset({"room-2"})},
    {"permitted_callers": frozenset({"bob"})},
])
async def test_an_empty_or_other_grant_denies_the_surface_and_the_call(
    overrides: dict[str, frozenset[str]],
) -> None:
    denied = _World(**overrides)
    assert denied.turn().surface.admitted.isdisjoint(_TOOLS)

    # A tool bound under another grant still meets the executor's own check.
    allowed = _World()
    turn = allowed.turn(f"like {_LINK}")
    allowed.executor._permitted_rooms = denied.executor._permitted_rooms
    allowed.executor._permitted_callers = denied.executor._permitted_callers
    for answer in (
        await turn.engage("like", link=_LINK),
        await turn.relation("list_requests"),
    ):
        assert answer["status"] == "refused"
        assert answer["reason"] in {"room_not_permitted", "caller_not_permitted"}
    assert _untouched(allowed) and allowed.adapter.list_requests_calls == []


def test_an_unmapped_caller_holds_neither_tool() -> None:
    assert _World().turn(caller="unknown").surface.admitted.isdisjoint(_TOOLS)


@pytest.mark.parametrize("surface", [{"dream_adaptor": "wake"}, {"subagent_job": "job-1"}])
def test_a_reflection_or_worker_holds_neither_tool(surface: dict[str, str]) -> None:
    world = _World(proactive_like_enabled=True)
    assert world.turn(surface=surface).surface.admitted.isdisjoint(_TOOLS)


# ---- Proactive likes ----


_SHOWN = frozenset({"graph-alice", "graph-bob", "graph-dana", "graph-far", "graph-alice-story",
                    "graph-dana-story"})


def test_the_proactive_grant_offers_engage_only_when_configured() -> None:
    scope = ToolScope(platform="signal", tag_turn=False, engagement=True,
                      proactive_social_engage=True)
    assert scope.admits("social_engage")
    assert not scope.admits("social_relation")
    assert _World().turn(proactive=True).surface.admitted.isdisjoint(_TOOLS)
    on = _World(proactive_like_enabled=True)
    assert on.turn(proactive=True).surface.admitted & _TOOLS == {"social_engage"}
    off_room = on.turn(proactive=True, room="room-2")
    assert off_room.surface.admitted.isdisjoint(_TOOLS)


async def test_a_proactive_like_takes_only_a_members_recorded_item() -> None:
    world = _World(proactive_like_enabled=True)
    turn = world.turn(proactive=True)

    async def engage(action: str = "like", shown: frozenset[str] = _SHOWN, **args: str) -> Any:
        return await turn("social_engage", action=action, shown=shown, **args)

    for action in ("unlike", "save", "unsave"):
        assert (await engage(action, item_handle="graph-alice"))["status"] == "refused"
    assert (await engage(link=_LINK))["status"] == "refused"
    assert (await engage(item_handle="graph-dana"))["reason"] == "proactive_member_only"
    assert (await engage(item_handle="graph-far"))["status"] == "nothing_found"
    unseen = await engage(shown=frozenset(), item_handle="graph-alice")
    assert unseen["status"] == "nothing_found" and "once more" in unseen["note"]
    assert _untouched(world)

    assert (await engage(item_handle="graph-alice"))["status"] == "ok"
    assert [call[1] for call in world.adapter.calls] == ["post:ALICE1"]


@pytest.mark.parametrize("proactive", [True, False], ids=["by herself", "asked"])
async def test_a_story_is_liked_until_it_ends_and_its_account_id_is_not_shown(
    proactive: bool,
) -> None:
    world = _World(proactive_like_enabled=True)

    async def engage(action: str = "like", handle: str = "graph-alice-story") -> Any:
        turn = world.turn("" if proactive else "like her story", proactive=proactive)
        return await turn("social_engage", action=action, item_handle=handle, shown=_SHOWN)

    assert (await engage("save"))["reason"] in ("unsupported", "proactive_not_permitted")
    assert (await engage(handle="graph-dana-story"))["status"] == "refused"
    world.now += timedelta(minutes=59)
    assert (await engage())["status"] == "ok"
    assert [call[1] for call in world.adapter.calls] == ["story:64_1001"]
    [[outcome]] = world.acts.outcomes.values()
    assert outcome.result == {"network": "instagram", "verb": "like", "target": "story:BA"}

    world.now += timedelta(minutes=1)
    ended = await engage("like" if proactive else "unlike")
    assert (ended["status"], ended["reason"]) == ("refused", "story_ended")
    assert len(world.adapter.calls) == 1


class _SlowAdapter(FakeSocialActionAdapter):
    """Holds every call open until released, so both callers are in flight together."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def execute(self, **kwargs: Any) -> ActionOutcome:
        outcome = await super().execute(**kwargs)
        await self.release.wait()
        return outcome


async def test_the_daily_allowance_holds_under_concurrent_passes() -> None:
    slow = _SlowAdapter()
    world = _World(
        proactive_like_enabled=True, proactive_like_daily_budget=1, adapters={"instagram": slow})

    def like(handle: str) -> Any:
        return world.turn(proactive=True)(
            "social_engage", action="like", item_handle=handle, shown=_SHOWN)

    calls = [asyncio.create_task(like(name)) for name in ("graph-alice", "graph-bob")]
    done, _ = await asyncio.wait(calls, return_when=asyncio.FIRST_COMPLETED, timeout=5)
    assert [task.result()["reason"] for task in done] == ["proactive_budget_spent"]
    slow.release.set()
    assert sorted(a["status"] for a in await asyncio.gather(*calls)) == ["ok", "refused"]
    assert len(slow.calls) == 1

    world.now += timedelta(days=1)
    assert (await like("graph-bob"))["status"] == "ok"


async def test_the_allowance_survives_a_restart_because_the_acts_are_its_ledger() -> None:
    world = _World(proactive_like_enabled=True, proactive_like_daily_budget=1)
    first = world.turn(proactive=True)
    args = {"action": "like", "shown": _SHOWN}
    assert (await first("social_engage", item_handle="graph-alice", **args))["status"] == "ok"
    restarted = _World(
        proactive_like_enabled=True, proactive_like_daily_budget=1, envelope=world.envelope)
    restarted.passes = world.passes
    answer = await restarted.turn(proactive=True)(
        "social_engage", item_handle="graph-bob", **args)
    assert answer["reason"] == "proactive_budget_spent"


# ---- The act envelope ----


async def test_one_pass_reserves_and_sends_an_act_once_even_when_it_times_out() -> None:
    world = _World()
    world.adapter.scripted_outcomes[(WriteCap.LIKE, "post:ALICE1")] = ActionOutcome(
        ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout")
    turn = world.turn(f"like {_LINK}")
    first = await turn.engage("like", link=_LINK)
    world.now += timedelta(seconds=5)
    # A second tool build in the same pass must not mint a new identity either.
    rebuilt = _Turn(world, f"like {_LINK}", "pass-1")
    second = await rebuilt.engage("like", link=_LINK)
    assert (first["status"], first["reason"]) == ("unavailable", "uncertain_timeout")
    assert (second["status"], second["reason"]) == ("refused", "duplicate_act")
    assert len(world.acts.acts) == len(world.adapter.calls) == 1
    (act_id,) = world.acts.acts
    assert [o.verdict for o in world.acts.outcomes[act_id]] == ["uncertain"]
    assert world.acts.acts[act_id].authority.pass_context == turn.authority.pass_context


async def test_a_rebuilt_pass_tells_its_acts_apart_in_any_order() -> None:
    world = _World(proactive_like_enabled=True)
    world.adapter.scripted_outcomes[(WriteCap.LIKE, "post:ALICE1")] = ActionOutcome(
        ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout")

    async def like(name: str, of: _World) -> Any:
        turn = _Turn(of, "", "pass-1", proactive=True)
        return await turn("social_engage", action="like", item_handle=name, shown=_SHOWN)

    assert (await like("graph-alice", world))["reason"] == "uncertain_timeout"
    rebuilt = _World(proactive_like_enabled=True, envelope=world.envelope,
                     adapters={"instagram": world.adapter})
    assert (await like("graph-bob", rebuilt))["status"] == "ok"
    assert (await like("graph-alice", rebuilt))["reason"] == "duplicate_act"
    assert [call[1] for call in world.adapter.calls] == ["post:ALICE1", "post:BOB2"]
    for act in world.acts.acts.values():
        assert act.identity.trigger_id == act.authority.pass_context.pass_id == "pass-1"


@pytest.mark.parametrize("ended", [None, ActionFailureKind.TIMEOUT, ActionFailureKind.UNAVAILABLE],
                         ids=["done", "uncertain", "failed"])
@pytest.mark.parametrize("first", ["asked", "her_own"])
async def test_by_herself_she_likes_no_post_a_second_time(
    first: str, ended: ActionFailureKind | None,
) -> None:
    world = _World(proactive_like_enabled=True)
    if ended is not None:
        world.adapter.scripted_outcomes[(WriteCap.LIKE, "post:ALICE1")] = ActionOutcome(
            ok=False, failure=ended, detail="generated")
    args = {"action": "like", "item_handle": "graph-alice", "shown": _SHOWN}
    turn = world.turn("like this") if first == "asked" else world.turn(proactive=True)
    earlier = await turn("social_engage", **args)
    assert (earlier["status"] == "ok") is (ended is None)
    world.now += timedelta(days=2)
    again = await world.turn(proactive=True)("social_engage", **args)
    assert (again["status"], again["reason"]) == ("refused", "proactive_done_before")
    other = await world.turn(proactive=True)(
        "social_engage", **{**args, "item_handle": "graph-bob"})
    assert other["status"] == "ok"
    assert [call[1] for call in world.adapter.calls] == ["post:ALICE1", "post:BOB2"]


async def test_a_pass_of_her_own_tells_only_a_member_who_asked() -> None:
    """A like a member asked for earlier runs in such a pass too, and its failure is theirs."""
    world = _World(proactive_like_enabled=True)
    turn = world.turn(proactive=True)
    args = {"action": "like", "shown": _SHOWN}
    answers = {
        "done": await turn("social_engage", item_handle="graph-alice", **args),
        "again": await turn("social_engage", item_handle="graph-alice", **args),
        "outsider": await turn("social_engage", item_handle="graph-dana", **args),
        "private": await turn(
            "social_engage", link="https://www.instagram.com/p/+85291234567/", **args),
    }
    assert {name: answer["status"] for name, answer in answers.items()} == {
        "done": "ok", "again": "refused", "outsider": "refused", "private": "refused"}
    assert answers["private"]["reason"] == "egress"
    for answer in answers.values():
        assert "Unless a member asked you" in answer["note"] and "Say so" not in answer["note"]
    not_done = {name for name, answer in answers.items() if "not done" in answer["note"]}
    assert not_done == {"outsider", "private"}


async def test_without_a_pass_the_triggering_message_is_the_identity() -> None:
    world = _World()
    turn = world.turn(f"like {_LINK}")
    first = await turn.tools["social_engage"](action="like", link=_LINK)
    world.now += timedelta(seconds=5)
    second = await turn.tools["social_engage"](action="like", link=_LINK)
    assert (first["status"], second["reason"]) == ("ok", "duplicate_act")
    assert len(world.adapter.calls) == 1


async def test_an_adapter_that_raises_leaves_the_act_uncertain() -> None:
    class _Broken(FakeSocialActionAdapter):
        async def execute(self, **kwargs: Any) -> ActionOutcome:
            raise RuntimeError("generated failure with a platform detail")

    world = _World(adapters={"instagram": _Broken()})
    answer = await world.turn(f"like {_LINK}").engage("like", link=_LINK)
    assert answer["reason"] == "uncertain_timeout"
    assert "platform detail" not in str(answer)


async def test_a_follow_timeout_is_settled_by_reading_back_not_by_retrying() -> None:
    world = _World()
    world.adapter.scripted_outcomes[(WriteCap.FOLLOW, "account:1001")] = ActionOutcome(
        ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout")
    world.adapter.state_map[(WriteCap.FOLLOW, "account:1001")] = True
    answer = await world.turn("follow @alice.ig").relation("follow", handle="alice.ig")
    assert answer["status"] == "ok"
    assert len(world.adapter.calls) == 1
    (act_id,) = world.acts.acts
    assert [o.verdict for o in world.acts.outcomes[act_id]] == ["uncertain", "done"]


@pytest.mark.parametrize(("progress", "present", "reason", "verdicts"), [
    ("in_flight", False, "uncertain_timeout", ["uncertain"]),
    ("in_flight", True, "uncertain_timeout", ["uncertain"]),
    ("unknown", False, "uncertain_timeout", ["uncertain"]),
    ("uncertain", False, "uncertain_timeout", ["uncertain"]),
    ("uncertain", None, "uncertain_timeout", ["uncertain"]),
    ("not_done", None, "reconciled_absent", ["uncertain", "failed"]),
])
async def test_a_lost_follow_fails_only_when_the_bridge_says_it_never_ran(
    progress: Any, present: bool | None, reason: str, verdicts: list[str],
) -> None:
    class _Scripted(FakeSocialActionAdapter):
        async def act_progress(self, *, act_id: str) -> Any:
            return progress if act_id in self.progress else "unknown"

    adapter = _Scripted()
    world = _World(adapters={"instagram": adapter})
    adapter.default_outcome = ActionOutcome(
        ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout")
    adapter.state_map[(WriteCap.FOLLOW, "account:1001")] = present
    answer = await world.turn("follow @alice.ig").relation("follow", handle="alice.ig")
    assert (answer["status"], answer["reason"]) == ("unavailable", reason)
    (act_id,) = world.acts.acts
    assert [o.verdict for o in world.acts.outcomes[act_id]] == verdicts


_RAW = re.compile(r"account:|\b(?:1001|9009)\b")


@pytest.mark.parametrize(("text", "target", "shown"), [
    ("follow Alice", {"person": "Alice"}, "target Alice"),
    ("follow @alice.ig", {"handle": "alice.ig"}, "target profile:"),
    (None, {"handle": "stranger.ig"}, "target profile:"),
])
@pytest.mark.parametrize("lost", [False, True])
async def test_a_follow_outcome_rendered_from_the_graph_names_no_account_id(
    text: str | None, target: dict[str, str], shown: str, lost: bool,
) -> None:
    world = _World()
    if lost:
        world.adapter.default_outcome = ActionOutcome(
            ok=False, failure=ActionFailureKind.TIMEOUT, detail="timeout")
        world.adapter.state_map = dict.fromkeys(
            [(WriteCap.FOLLOW, f"account:{igid}") for igid in ("1001", "9009")], True)
    if text is None:
        asked = await _asked(world)
        text, target = asked["ask_them_to_send"], {"confirmation_id": asked["confirmation_id"]}
    done = await world.turn(text).relation("follow", **target)
    assert done["status"] == "ok" and not _RAW.search(str(done))

    (act_id,), (act,) = world.acts.acts, world.acts.acts.values()
    assert "account:" in act.destination  # the private record keeps the exact target
    outcome = world.acts.outcomes[act_id][-1]
    images = {
        "nora_act": {"act_kind": act.kind, "executor": act.identity.executor,
                     "destination": act.destination, "fulfils": act.fulfils},
        "nora_act_outcome": {"verdict": outcome.verdict, "result": outcome.result},
    }
    rendered = render_graph_rows([
        RetrievedRow(
            graph_id=source, kind="item", source=source, basis="observed", reasoning=None,
            confidence=None, occurred_at=_NOW, asserted_at=_NOW, valid_from=None, valid_to=None,
            state="live", origin_room=_ROOM, room_id=f"signal:{_ROOM}", exposure="internal",
            identities=(), content=_content(source, image, None), edges=(), evidence=(),
            close_when={}, distance=None, already_shown=False,
        ) for source, image in images.items()
    ], now=_NOW, reading_room=RoomFacts("signal", frozenset({_ROOM}), _UNIT, None),
        dm_rooms=frozenset())
    assert "Verdict done" in rendered and shown in rendered
    assert not _RAW.search(rendered)


async def test_platform_text_never_reaches_the_answer_or_the_act_record() -> None:
    world = _World()
    leak = "user 1001 blocked by checkpoint at generated/path"
    world.adapter.default_outcome = ActionOutcome(
        ok=False, failure=ActionFailureKind.REFUSED, detail=leak)
    answer = await world.turn(f"like {_LINK}").engage("like", link=_LINK)
    assert (answer["status"], answer["reason"]) == ("refused", "bridge_refused")
    (act_id,) = world.acts.acts
    assert world.acts.outcomes[act_id][-1].result == {
        "failure": "refused", "detail": "unavailable"}


async def test_a_halted_account_spends_no_confirmation() -> None:
    world = _World()
    asked = await _asked(world)
    code, words = asked["confirmation_id"], asked["ask_them_to_send"]
    world.adapter.halted = True
    halted = await world.turn(words).relation("follow", confirmation_id=code)
    assert halted["reason"] == "account_halted"
    world.adapter.halted = False
    done = await world.turn(words).relation("follow", confirmation_id=code)
    assert done["status"] == "ok"


async def test_list_requests_returns_handles_only_and_records_no_act() -> None:
    world = _World()
    turn = world.turn("any follow requests?")
    assert (await turn.relation("list_requests"))["status"] == "nothing_found"
    world.adapter.pending_requests = [PendingFollowRequest(username="new.friend")]
    answer = await turn.relation("list_requests")
    assert answer["requests"] == [{"username": "new.friend"}]
    assert _untouched(world)


def test_social_actions_config_is_disabled_by_default_and_fail_closed() -> None:
    cfg = SocialActionsConfig()
    assert (cfg.enabled, cfg.tier1_enabled, cfg.tier2_enabled) == (False, False, False)
    assert cfg.proactive_like_enabled is False
    assert cfg.enabled_networks == cfg.permitted_rooms == cfg.permitted_callers == ()
    with pytest.raises(ValidationError):
        SocialActionsConfig(tier1_enabled=True)
    with pytest.raises(ValidationError):
        SocialActionsConfig(enabled=True, proactive_like_enabled=True)


def test_many_polite_words_cost_no_time() -> None:
    target = ResolvedTarget("account:1001", "user_explicit", handle="alice.ig")
    began = time.perf_counter()
    assert not commands("follow @alice.ig" + " thx" * 200 + " x", WriteCap.FOLLOW, target)
    assert commands("follow @alice.ig, please, thx", WriteCap.FOLLOW, target)
    assert time.perf_counter() - began < 1


async def test_a_question_mark_behind_a_link_is_no_command_to_follow() -> None:
    world = _World()
    answer = await world.turn("follow https://www.instagram.com/alice.ig/?").relation(
        "follow", handle="alice.ig")
    assert answer["status"] == "refused"
    assert _untouched(world)


async def test_social_action_schemas_stay_platform_agnostic() -> None:
    world = _World()
    turn = world.turn(f"like {_LINK}")
    for name in ("social_engage", "social_relation"):
        spec = str(turn.tools[name].tool_spec).lower()
        for platform in ("instagram", "threads", "linkedin", "twitter"):
            assert platform not in spec, f"{name} schema mentions {platform}"
    two = _World(
        adapters={"instagram": world.adapter, "other": FakeSocialActionAdapter()},
        enabled_tiers={"instagram": frozenset({1, 2}), "other": frozenset({1, 2})},
    )
    ambiguous = await two.turn(f"like {_LINK}").engage("like", link=_LINK)
    assert ambiguous["status"] == "unavailable" and _untouched(world)
