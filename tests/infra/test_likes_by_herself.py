"""A member's post or story, the reflection that intends a like, and the pass of her own that
gives it.

The models are scripted, but each takes its handles from the prompt it was really shown."""

import json
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from nora.agent.dreamer import RegistryToolSource
from nora.agent.registry import ToolRegistry
from nora.domain.social_actions import WriteCap
from nora.domain.social_stream import SocialItem
from nora.domain.ticks import tick_of_at
from nora.infra.social import PersonsSubjectIndex
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory import ActEnvelope, WakeClaim, WakeClosed
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.recorded_social_items import SqlRecordedSocialItems
from nora.obs.metrics import Metrics
from nora.policy import Policy
from nora.social.app.actions import SocialActionExecutor
from nora.testing import FakeSocialActionAdapter
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_pass_leftovers import opening, wiring
from tests.infra.test_proactive_pass import ScriptedRunner, setup
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT, Scenario
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_runner import WakeModel, runner

_CAPTION = "First pot from the new kiln!"
_CONTENT = "Like the post about the first pot, with no message, because they waited weeks for it."
_STORY_ENDS = AT + timedelta(hours=24)


class _Wake(WakeModel):
    """Commits what `decide` makes of the prompt."""

    def __init__(self, decide: Callable[[str], dict[str, Any]]) -> None:
        super().__init__([ScriptedTurn(tool_calls=[("graph_commit", {})])])
        self.decide = decide

    async def stream(self, *args: Any, **kwargs: Any):
        if self.turn == 0:
            prompt = (kwargs.get("messages") or args[0])[0]["content"][0]["text"]
            self._inputs[0] = json.dumps({"operations": [self.decide(prompt)]})
        async for event in super().stream(*args, **kwargs):
            yield event


class _LikesTheShownPost(ScriptedRunner):
    """Likes the post by the handle its prompt gives, then ends."""

    async def invoke(self, **call: Any):
        self.scripts = iter([(("social_engage", {
            "action": "like", "item_handle": _handle(call["tag_message"], _CAPTION)}),)])
        return await super().invoke(**call)


def _handle(prompt: str, words: str) -> str:
    found = re.search(rf"^\[(\w+)\].*{re.escape(words)}", prompt, re.MULTILINE)
    assert found, prompt
    return found[1]


@dataclass
class _World:
    scenario: Scenario
    now: datetime = AT
    off: set[str] = field(default_factory=set)
    reflected: set[str] = field(default_factory=set)

    async def start(self, *, story: bool = False) -> None:
        scenario = self.scenario
        kind = "story_frame" if story else "post"
        bind_sql_clock(scenario.engine, lambda: self.now)
        rooms = tuple(replace(room, proactive=True) for room in scenario.policy.rooms())
        scenario.policy = Policy(rooms, _by_id={(r.platform, a): r for r in rooms for a in r.ids})
        await pointers(scenario)
        registration = SqlItemRegistration(
            RegistrationScope(scenario.policy, scenario.persons),
            RuntimeRevisions({}, scenario.policy, scenario.persons), clock=lambda: self.now)
        await SqlSocialStreamStore(scenario.engine, registration=registration).insert_item(
            SocialItem(network="instagram", item_id="64", account="1001", kind=kind,
                       taken_at=AT, expires_at=_STORY_ENDS if story else None, caption=_CAPTION,
                       alt_text=None, media=()),
            person=PERSON, origin="poll", seen_at=AT)
        self.bridge = FakeSocialActionAdapter()
        self.executor = SocialActionExecutor(
            adapters={"instagram": self.bridge},
            subjects=PersonsSubjectIndex(scenario.persons, scenario.policy), accounts=None,
            envelope=ActEnvelope(wiring(scenario, clock=lambda: self.now)[1]),
            signing_secret=b"generated", enabled_tiers={"instagram": frozenset({1})},
            proactive_like_enabled=True, permitted_rooms=frozenset({ROOM}),
            recorded_items=SqlRecordedSocialItems(
                scenario.engine, lambda: self.now, social_off=self._who_is_off),
            clock=lambda: self.now)

    async def _who_is_off(self, among: Collection[str]) -> frozenset[str]:
        return frozenset(among) & self.off

    async def reflect(self, name: str, decide: Callable[[str], dict[str, Any]]) -> str:
        """One wake over what waits; the prompt it was shown."""
        self.now += timedelta(minutes=10)
        model = _Wake(decide)
        source = RegistryToolSource(
            registry=ToolRegistry(social_actions=self.executor), store=None,
            persons=self.scenario.persons, metrics=Metrics())
        waiting = tuple(s for s in await SqlGraphStimuli(self.scenario.engine).read(UNIT)
                        if s.kind != "intention_due" and s.graph_id not in self.reflected)
        self.reflected |= {s.graph_id for s in waiting}
        assert await runner(self.scenario, model, lookup_source=source).run(
            WakeClaim(GROUP, waiting, self.now, name)) == WakeClosed()
        assert '"status": "ok"' in str(model.seen[-1][-1]), model.seen[-1][-1]
        return model.prompt()

    async def intend(self) -> str:
        return await self.reflect("intends-a-like", lambda prompt: opening(
            content=_CONTENT, owed_to=PERSON, delivery="choose_moment", rooms=[f"signal:{ROOM}"],
            trigger={"kind": "time", "at": (self.now + timedelta(minutes=5)).isoformat()},
            citations=[_handle(prompt, _CAPTION)]))

    async def come_due(self) -> tuple[Any, list[str]]:
        """The pass that takes the intention up: the tool's answers, and what a room was sent."""
        self.now += timedelta(minutes=6)
        await SqlDueSchedules(self.scenario.engine).publish_due(tick_of_at(self.now))
        speaker = _LikesTheShownPost()
        poller, sender, _ = setup(
            self.scenario, speaker, now=lambda: self.now, social_actions=self.executor)
        await poller.poll()
        await poller.poll()
        [answer] = speaker.results
        assert _CONTENT in speaker.calls[0]["tag_message"].split("<intention_due_now ", 1)[1]
        return answer, sender.texts

    def liked(self) -> list[tuple[WriteCap, str]]:
        return [(verb, target) for verb, target, *_ in self.bridge.calls]


@pytest.fixture
async def world(scenario: Scenario) -> _World:
    world = _World(scenario)
    await world.start()
    return world


async def test_a_members_post_leads_to_one_like_and_no_message(world: _World) -> None:
    first = await world.intend()
    offered = first.split("Proactive acts per room:", 1)[1]
    assert offered.count("social_engage") == 1  # only the room that is permitted

    answer, sent = await world.come_due()
    assert (answer["status"], sent) == ("ok", [])
    assert "without a message" in answer["note"]
    assert world.liked() == [(WriteCap.LIKE, "post:BA")]

    # The next reflection meets the deed beside the intention, and settles it.
    second = await world.reflect("settles-the-like", lambda prompt: {
        "op": "drop", "base": _handle(prompt, _CONTENT)})
    assert "1 social action (done); ended silent" in second
    rows = (await _rows(world.scenario.engine, INTENTION)).values()
    assert {row["state"] for row in rows} == {"superseded", "ended"}


async def test_a_member_who_turned_social_reading_off_meanwhile_gets_no_like(
    world: _World,
) -> None:
    await world.intend()
    world.off.add(PERSON)
    answer, sent = await world.come_due()
    assert (answer["status"], sent, world.liked()) == ("nothing_found", [], [])


@pytest.mark.parametrize("ended", [False, True], ids=["up", "ended"])
async def test_a_members_story_gets_its_like_only_while_it_is_up(
    scenario: Scenario, ended: bool,
) -> None:
    world = _World(scenario)
    await world.start(story=True)
    if ended:
        world.now = _STORY_ENDS - timedelta(minutes=15)  # Reflected on 5 minutes before the end.
    prompt = await world.intend()
    [shown] = [line for line in prompt.splitlines() if _CAPTION in line]
    assert "Social story frame" in shown and "Up until" in shown

    answer, sent = await world.come_due()
    assert sent == [] and answer["status"] == ("refused" if ended else "ok")
    assert world.liked() == ([] if ended else [(WriteCap.LIKE, "story:64_1001")])
