"""A look at a group that went quiet (docs/design/cognition/loop.md «Passes»), on real Postgres:
the real intake, runner, pipeline and deliverer with a scripted model. Time is a value: a look is
made due by hand. Generated placeholders."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import COMPUTER_TOOLS
from nora.agent.surface import quiet_look_tools
from nora.app.bridge_reader import record_intake_event
from nora.app.quiet_look import QuietLooks
from nora.domain.engagement import QUIET_LOOK, WENT_ON
from nora.domain.lineage import room_key
from nora.domain.models import NormalizedMessage
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, GRAPH_STIMULUS, NORA_PASS_OUTPUT
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES, ROOM_HOLD
from nora.memory.app.act_scope import begin_pass_tool, record_pass_tool
from nora.platform.bridge.envelope import Envelope, canonical_source_key
from nora.platform.bridge.rehydrate import message_to_dict
from nora.policy import Policy
from tests.integration.portal_world import (
    GROUP,
    OTHER,
    PERSON,
    Echo,
    Process,
    World,
    build_world,
    due,
    process,
    turn_row,
)

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000
QUIET = 120.0
ACCOUNTS = {PERSON: "+00000000002", OTHER: "+00000000003"}


def _policy(world: World, **grants: bool) -> Policy:
    (group,) = world.policy.conversations
    group = replace(group, **{"ambient": True, "proactive": True, **grants})
    return replace(world.policy, conversations=(group,), _by_id={("signal", GROUP): group})


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    built.persons = replace(built.persons, index={
        ("signal", account): person for person, account in ACCOUNTS.items()})
    built.policy = _policy(built)
    try:
        yield built
    finally:
        await built.engine.dispose()


class Looks(Echo):
    """Says `said`, or sends nothing and ends in `prose`. `meanwhile` happens as it begins."""

    def __init__(self, said: str | None = None, *, prose: str = "I leave them to it.",
                 meanwhile: Callable[[], Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.said, self.prose, self.meanwhile = said, prose, meanwhile
        self.owed: list[bool] = []

    async def invoke(self, *, tools, guard, ctx, **kwargs):
        self.owed.append(kwargs["answer_owed"])
        self.texts = (self.said,) if self.said is not None else ()
        if self.meanwhile is not None:
            await self.meanwhile()
        if self.said is not None:
            return await super().invoke(tools=tools, guard=guard, ctx=ctx, **kwargs)
        self.invocations += 1
        self.shown.append({"tools": {t.tool_name for t in tools}, "prompt": "".join(
            part["text"] for m in kwargs["pre_fill"] for part in m["content"]
        ) + kwargs["tag_message"]})
        self.entered.set()
        if self.hold is not None:
            await self.hold.wait()
        return "end_turn", self.prose, TagTrace(
            tag_id=ctx.tag_id, conversation_id=ctx.message.conversation_id,
            messages=(), transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=0)


@dataclass
class Room:
    """The group, and the one Nora process that lives in it."""

    world: World
    nora: Process
    at: int = MS
    looks: list[int] = field(default_factory=list)

    async def say(self, text: str, **more: Any) -> None:
        """Somebody says it, and all but a look that it opens is done."""
        await self.accept(text, **more)
        await self.work()

    async def accept(
        self, text: str, *, who: str = PERSON, after: float = 5, **more: Any,
    ) -> None:
        """Somebody says it: Nora has it, and nothing is done about it yet."""
        self.at += int(after * 1000)
        account = ACCOUNTS.get(who, who)
        source = canonical_source_key("signal", "generated", GROUP, "message", f"{self.at}")
        message = NormalizedMessage(
            "signal", GROUP, "group", account, who, self.at, text, {}, message_id=f"m{self.at}",
            **more)
        await record_intake_event(self.world.bridge, Envelope(
            platform="signal", account_key="generated", kind="message", source_key=source,
            event_id=f"event-{self.at}", conversation_id=GROUP, conversation_type="group",
            sender_id=account, sender_name=who, sent_ms=self.at, received_ms=self.at,
            queued_ms=self.at, time_quality="upstream", message=message_to_dict(message),
            admission_rev=1))

    async def work(self) -> None:
        while (work := await self.nora.runner._claim_next()) is not None:
            await self.nora.runner._execute(work)

    async def rows(self) -> list[dict[str, Any]]:
        async with self.world.engine.connect() as conn:
            return [dict(row) for row in (await conn.execute(sa.select(BRIDGE_WORK).where(
                BRIDGE_WORK.c.payload["occasion"].as_string() == QUIET_LOOK,
            ).order_by(BRIDGE_WORK.c.id))).mappings()]

    async def goes_quiet(self) -> list[dict[str, Any]]:
        """Every look has waited its time, and is taken; what became of each."""
        for row in await self.rows():
            if row["state"] in ("pending", "retryable_failure"):
                await due(self.world, row["id"])
        await self.work()
        return await self.rows()

    async def items(self, table: Any) -> list[dict[str, Any]]:
        async with self.world.engine.connect() as conn:
            return [dict(row) for row in (await conn.execute(sa.select(table))).mappings()]


def _live(world: World, model: Echo, *, on: bool = True, **more: Any) -> Room:
    looks = QuietLooks(world.engine, world.record_store(), world.policy, QUIET) if on else None
    nora = process(world, model, looks=looks, **more)
    if not on:
        nora.runner._live_platforms = None
    return Room(world, nora)


async def test_a_room_that_went_quiet_is_looked_at_once_and_she_may_answer_there(world):
    model = Looks("Your fixture is with Other")
    room = _live(world, model)
    await room.say("who has my fixture?")
    await room.say("I lent it to somebody")
    waits = await room.rows()
    assert model.invocations == 0 and {row["state"] for row in waits} == {"pending"}
    assert all(100 < (row["due_at"] - row["created_at"]).total_seconds() < 140 for row in waits)

    first, second = await room.goes_quiet()

    assert model.invocations == 1, "one look for the spell, not one for each message"
    assert first["result"]["admission"] == "no_quiet_spell"
    assert (second["state"], second["result"]["disposition"]) == ("done", "message_send")
    assert [text for _, text in room.nora.sink.sent] == ["Your fixture is with Other"]
    prompt = model.shown[0]["prompt"]
    assert "Nobody has called you" in prompt and "Somebody just called you" not in prompt
    assert model.owed == [False]
    # Nobody asked, so it has the tools of a pass nobody called: nothing that others would notice.
    assert "message_send" in model.shown[0]["tools"]
    assert not model.shown[0]["tools"] & {"member_update", "video_create", "document_publish"}
    assert await room.goes_quiet() == [first, second] and model.invocations == 1


async def test_what_the_graph_is_searched_for_is_all_that_was_said_since_the_quiet(world):
    asked = []

    class Graph:
        async def prompt(self, *args, words=None, **kwargs):
            asked.append(words)
            return [], "", frozenset()

    model = Looks()
    room = _live(world, model, graph=Graph())
    await room.say("an older matter")
    await room.say("I cannot find my fixture", after=QUIET + 1)
    await room.say("who did I lend it to")
    await room.goes_quiet()
    assert asked == ["I cannot find my fixture\nwho did I lend it to"]


async def test_silence_is_recorded_and_wakes_nothing(world):
    model = Looks()
    room = _live(world, model)
    await room.say("a lazy evening")
    before = await room.items(GRAPH_STIMULUS)

    (look,) = await room.goes_quiet()

    assert (look["state"], look["result"]["disposition"]) == ("done", "silent")
    assert room.nora.sink.sent == [], "her closing prose is no message"
    kept = await room.items(NORA_PASS_OUTPUT)
    assert "silence" in {row["output_kind"] for row in kept}
    assert {row["occasion"] for row in kept} == {"proactive"}
    assert await room.items(GRAPH_STIMULUS) == before and await room.items(GRAPH_DEED) == []


async def test_a_look_that_read_something_and_said_nothing_wakes_nothing_either(world):
    room = _live(world, Looks())

    async def looks_it_up():
        call = {"toolUseId": "generated", "name": "graph_search", "input": {}}
        begin_pass_tool(call, native=True)
        await record_pass_tool(call, "ok", {})

    await room.say("where is my fixture?")
    room.nora.model.meanwhile = looks_it_up
    before = await room.items(GRAPH_STIMULUS)
    await room.goes_quiet()
    (deed,) = await room.items(GRAPH_DEED)
    assert deed["outcome"] == "silent" and await room.items(GRAPH_STIMULUS) == before


@pytest.mark.parametrize("on, grants", [
    (False, {}), (True, {"proactive": False}), (True, {"ambient": False}),
], ids=["switch off", "may not speak unasked", "no ambient"])
async def test_no_look_is_owed_where_she_may_not_look(world, on, grants):
    world.policy = _policy(world, **grants)
    room = _live(world, Looks("Unwanted"), on=on)
    await room.say("anybody there?")
    assert await room.goes_quiet() == [] and room.nora.sink.sent == []


async def test_a_look_that_waits_ends_when_the_switch_or_the_permission_goes(world):
    model = Looks("Unwanted")
    room = _live(world, model)
    await room.say("anybody there?")
    room.nora.runner._looks._policy = _policy(world, proactive=False)
    assert (await room.goes_quiet())[0]["result"]["admission"] == "no_quiet_spell"
    await room.say("and now?")
    room.nora.runner._looks = None
    assert len(await room.goes_quiet()) == 1, "no more is owed while it is off"
    assert model.invocations == 0


async def test_no_look_waits_or_speaks_where_the_room_withdrew_ambient(world):
    """Both permissions are asked as they are now: when it is taken, and before it sends."""
    model = Looks("Unwanted")
    room = _live(world, model)
    looks = room.nora.runner._looks
    await room.say("anybody there?")
    looks._policy = _policy(world, ambient=False)
    assert (await room.goes_quiet())[0]["result"]["admission"] == "no_quiet_spell"
    assert model.invocations == 0

    async def withdrawn():
        looks._policy = _policy(world, ambient=False)

    looks._policy = _policy(world)
    model.meanwhile = withdrawn
    await room.say("another day", after=QUIET + 1)
    await room.goes_quiet()
    assert model.invocations == 1 and room.nora.sink.sent == []


async def test_no_look_when_nora_was_called_in_the_spell(world):
    model = Looks(prose="")
    room = _live(world, model)
    await room.say("nora what is new?")
    assert (model.invocations, room.nora.sink.sent) == (1, []), "she left it unanswered"
    await room.say("never mind")
    (look,) = await room.goes_quiet()
    assert look["result"]["admission"] == "no_quiet_spell" and model.invocations == 1


async def test_no_look_at_her_own_words_nor_at_a_talk_she_was_in(world):
    model = Looks("Hello")
    room = _live(world, model)
    await room.say("good evening")
    async with world.engine.begin() as conn:  # a plan of hers came due and was sent
        await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id=GROUP, conversation_type="group", is_nora=1,
            sender_id="generated-self", ts=room.at + 1000, body="A planned line",
            delivery_status="sent"))
    assert (await room.goes_quiet())[0]["result"]["admission"] == "no_quiet_spell"
    await room.say("thanks")
    assert (await room.goes_quiet())[1]["result"]["admission"] == "no_quiet_spell"
    await room.say("another day", after=QUIET + 1)
    await room.goes_quiet()
    assert model.invocations == 1, "a new spell has its look"


async def test_no_look_while_a_turn_holds_the_room(world):
    model = Looks("Unwanted")
    room = _live(world, model)
    await room.say("anybody there?")
    hold = await room.nora.runner._slots.try_acquire(("signal", GROUP))
    assert hold is not None
    (look,) = await room.goes_quiet()
    assert (look["state"], look["result"]["waiting_for"]) == ("pending", "speaking_slot_busy")
    assert model.invocations == 0
    await room.nora.runner._slots.release_and_dispatch(("signal", GROUP))
    assert (await room.goes_quiet())[0]["state"] == "done" and model.invocations == 1


async def test_a_message_that_arrives_during_the_look_ends_it_and_has_its_own(world):
    room = _live(world, Looks())
    model = room.nora.model

    async def somebody_speaks():
        model.meanwhile = None
        await room.say("found it already")

    await room.say("where is my fixture?")
    model.said, model.meanwhile = "With Other", somebody_speaks
    before = {row["graph_id"] for row in await room.items(GRAPH_STIMULUS)}
    looks = await room.goes_quiet()
    assert looks[0]["result"]["disposition"] == "silent" and room.nora.sink.sent == []
    assert WENT_ON in {row["silence_reason"] for row in await room.items(NORA_PASS_OUTPUT)}
    deeds = {row["graph_id"] for row in await room.items(GRAPH_DEED)}
    after = {row["graph_id"] for row in await room.items(GRAPH_STIMULUS)}
    assert not deeds & (after - before), "a look that said nothing wakes nothing"
    model.said = "Good"
    assert (await room.goes_quiet())[1]["result"]["disposition"] == "message_send"



async def test_a_message_that_is_accepted_and_not_yet_written_counts_as_spoken(world):
    room = _live(world, Looks())
    model = room.nora.model

    async def somebody_speaks():
        model.meanwhile = None
        await room.accept("found it already")

    await room.say("where is my fixture?")
    model.said, model.meanwhile = "With Other", somebody_speaks
    (look, _) = await room.goes_quiet()
    assert look["result"]["disposition"] == "silent" and room.nora.sink.sent == []

    before = model.invocations
    await room.accept("and my other one?")
    looks = await room.goes_quiet()
    assert looks[1]["result"]["admission"] == "no_quiet_spell" and model.invocations == before


async def test_a_look_has_nothing_that_takes_words_of_the_room_outside(world):
    model = Looks()
    room = _live(world, model)
    room.nora.runner._engagement._tool_registry._withheld = frozenset()  # as if all were wired
    await room.say("is that pain a bad sign?")
    await room.goes_quiet()
    tools = model.shown[0]["tools"]
    assert {"message_send", "transcript_search", "location_read"} <= tools
    assert {"graph_search", "graph_read"} <= quiet_look_tools()
    outside = {name for name, tool in NATIVE_TOOLS.items() if tool.outside}
    assert not tools & (outside | COMPUTER_TOOLS), sorted(tools & (outside | COMPUTER_TOOLS))


async def test_a_call_ends_a_look_that_runs_and_takes_its_room(world):
    model = Looks("Unwanted", hold=asyncio.Event())
    room = _live(world, model)
    await room.say("where is my fixture?")
    (look,) = await room.rows()
    await due(world, look["id"])
    running = asyncio.create_task(room.work())
    try:
        await asyncio.wait_for(model.entered.wait(), 30)
        model.hold, model.said = None, "With Other"
        await room.say("nora where is it?")
        await asyncio.wait_for(running, 10)  # nobody let the look's model go
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    async with world.engine.connect() as conn:
        [call] = await conn.scalars(sa.select(BRIDGE_WORK.c.id).where(
            BRIDGE_WORK.c.kind == "turn", BRIDGE_WORK.c.id != look["id"]))
    await due(world, call)
    (ended,) = await room.goes_quiet()
    assert (await turn_row(world, call))["result"]["disposition"] == "message_send"
    assert [text for _, text in room.nora.sink.sent] == ["With Other"]
    assert ended["result"]["admission"] == "no_quiet_spell" and model.invocations == 2


async def _dies(world: World, work_id: int) -> None:
    """The process that had the look stopped: its hold on the room and its lease have run out."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ROOM_HOLD).where(
            ROOM_HOLD.c.room == room_key("signal", GROUP),
        ).values(held_until=sa.func.now() - sa.text("interval '1 second'")))
    await due(world, work_id, lease=True)


@pytest.mark.parametrize("dies", ["while it waits", "before the model answers", "after it spoke"])
async def test_a_look_is_neither_lost_nor_done_twice_when_its_process_dies(world, dies):
    held = asyncio.Event() if dies == "before the model answers" else None
    first = Looks("With Other", hold=held)
    room = _live(world, first)
    await room.say("where is my fixture?")
    (look,) = await room.rows()
    await due(world, look["id"])
    running = None
    if dies == "before the model answers":
        running = asyncio.create_task(room.work())
        await asyncio.wait_for(first.entered.wait(), 30)
    elif dies == "after it spoke":
        async def stops(*_args, **_more):
            raise asyncio.CancelledError
        finish, room.nora.runner._finish = room.nora.runner._finish, stops
        repark, room.nora.runner._repark = room.nora.runner._repark, _nothing
        with contextlib.suppress(asyncio.CancelledError):
            await room.work()
        room.nora.runner._finish, room.nora.runner._repark = finish, repark
    if dies != "while it waits":
        await _dies(world, look["id"])
    heir = _live(world, Looks("With Other"))
    try:
        await heir.nora.runner._store.expire_leases()
        await heir.goes_quiet()
        row = await turn_row(world, look["id"])
    finally:
        if running is not None:
            running.cancel()
            with contextlib.suppress(BaseException):
                await running
    sent = [*room.nora.sink.sent, *heir.nora.sink.sent]
    assert [text for _, text in sent] == ["With Other"]
    assert row["state"] == ("uncertain" if dies == "after it spoke" else "done")
    assert heir.nora.model.invocations == (0 if dies == "after it spoke" else 1)


async def _nothing(*_args: Any, **_more: Any) -> None:
    """A process that is gone writes nothing."""


async def test_a_call_right_after_a_look_is_answered(world):
    room = _live(world, Looks("Evening"))
    await room.say("a lazy evening")
    await room.goes_quiet()
    await room.say("nora are you there?")
    assert len(room.nora.sink.sent) == 2


async def test_a_look_is_void_when_its_message_is_gone_or_its_sender_may_not_speak(world):
    model = Looks("Unwanted")
    room = _live(world, model)
    await room.say("forget this")
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).values(hidden_at=room.at))
    assert (await room.goes_quiet())[0]["result"]["admission"] == "no_quiet_spell"
    await room.say("who am I?", who="+00000000009", after=QUIET + 1)
    assert (await room.goes_quiet())[1]["result"]["admission"] == "sender_not_allowed"
    assert model.invocations == 0


async def test_a_look_that_keeps_failing_ends_without_a_word(world):
    class Fails(Looks):
        async def invoke(self, **kwargs):
            self.invocations += 1
            raise RuntimeError("generated model fault")

    room = _live(world, Fails())
    await room.say("anybody there?")
    for _ in range(8):
        looks = await room.goes_quiet()
    assert looks[0]["state"] == "failed_retained" and room.nora.sink.sent == []
    assert room.nora.model.invocations <= 6
    assert await room.items(GRAPH_DEED) and not [
        row for row in await room.items(GRAPH_STIMULUS) if row["kind"] == "leftovers"]
