"""A look at a group that went quiet (docs/design/cognition/loop.md «Passes»), on real Postgres:
the real intake, runner, pipeline and deliverer with a scripted model. Time is a value: a look is
made due by hand. Generated placeholders."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import COMPUTER_TOOLS
from nora.agent.guards import Deliverer
from nora.agent.surface import quiet_look_tools
from nora.app.bridge_reader import record_intake_event
from nora.app.quiet_look import QuietLooks
from nora.domain.documents import RevisionIn
from nora.domain.engagement import QUIET_LOOK
from nora.domain.lineage import room_key
from nora.domain.models import ConversationTarget, EditTarget, NormalizedMessage, Touch
from nora.domain.ports import OutboundQuote
from nora.domain.room_hold import HoldLost
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.engagement.documents_context import DocumentsContextReader
from nora.engagement.slots import RoomHold
from nora.engagement.stages import turn
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_DEED,
    GRAPH_STIMULUS,
    NORA_ACT,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES, ROOM_HOLD
from nora.memory.app.act_scope import begin_pass_tool, record_pass_tool
from nora.obs.metrics import Metrics
from nora.platform.bridge.envelope import Envelope, canonical_source_key
from nora.platform.bridge.rehydrate import message_to_dict
from nora.policy import Policy
from nora.testing import FakeDocumentStore
from nora.testing.documents import FakeDocumentReaders
from tests.fakes import SinkSender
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


SECOND = "fixture-group-2"


def _policy(world: World, **grants: Any) -> Policy:
    group = replace(world.policy.conversations[0], **{"ambient": True, "proactive": True, **grants})
    second = replace(group, ids=frozenset({SECOND}), primary_id=SECOND)
    return replace(world.policy, conversations=(group, second),
                   _by_id={("signal", GROUP): group, ("signal", SECOND): second})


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
    """Says `said` (a text, or a call's arguments), or sends nothing and ends in `prose`. A call to
    Nora is answered at once, whatever a look waits for. `meanwhile` happens as it begins."""

    def __init__(self, said: str | dict[str, Any] | None = None, *,
                 prose: str = "I leave them to it.",
                 meanwhile: Callable[[], Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.said, self.prose, self.meanwhile = said, prose, meanwhile
        self.owed: list[bool] = []

    async def invoke(self, *, tools, guard, ctx, **kwargs):
        self.owed.append(kwargs["answer_owed"])
        if kwargs["answer_owed"] and self.hold is not None:
            hold, self.hold = self.hold, None
            try:
                return await super().invoke(tools=tools, guard=guard, ctx=ctx, **kwargs)
            finally:
                self.hold = hold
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
        self, text: str, *, who: str = PERSON, after: float = 5, where: str = GROUP, **more: Any,
    ) -> None:
        """Somebody says it: Nora has it, and nothing is done about it yet."""
        self.at += int(after * 1000)
        account = ACCOUNTS.get(who, who)
        source = canonical_source_key("signal", "generated", where, "message", f"{self.at}")
        message = NormalizedMessage(
            "signal", where, "group", account, who, self.at, text, {}, message_id=f"m{self.at}",
            **more)
        await record_intake_event(self.world.bridge, Envelope(
            platform="signal", account_key="generated", kind="message", source_key=source,
            event_id=f"event-{self.at}", conversation_id=where, conversation_type="group",
            sender_id=account, sender_name=who, sent_ms=self.at, received_ms=self.at,
            queued_ms=self.at, time_quality="upstream", message=message_to_dict(message),
            admission_rev=1))

    async def work(self) -> None:
        while (work := await self.nora.runner._claim_next()) is not None:
            await self.nora.runner._execute(work)

    async def rows(self) -> list[dict[str, Any]]:
        async with self.world.engine.connect() as conn:
            return [dict(row) for row in (await conn.execute(sa.select(BRIDGE_WORK).where(
                BRIDGE_WORK.c.kind == QUIET_LOOK,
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
    assert first["result"]["disposition"] == "no_quiet_spell"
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
        async def prompt(self, _name, ctx, **kwargs):
            asked.append(ctx.words)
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
    assert {row["silence_reason"] for row in kept} >= {"“I leave them to it.”"}
    assert await room.items(GRAPH_STIMULUS) == before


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
    assert (await room.goes_quiet())[0]["result"]["disposition"] == "no_quiet_spell"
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
    assert (await room.goes_quiet())[0]["result"]["disposition"] == "no_quiet_spell"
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
    assert look["result"]["disposition"] == "no_quiet_spell" and model.invocations == 1


async def test_no_look_at_her_own_words_nor_at_a_talk_she_was_in(world):
    model = Looks("Hello")
    room = _live(world, model)
    await room.say("good evening")
    async with world.engine.begin() as conn:  # a plan of hers came due and was sent
        await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id=GROUP, conversation_type="group", is_nora=1,
            sender_id="generated-self", ts=room.at + 1000, body="A planned line",
            delivery_status="sent"))
    assert (await room.goes_quiet())[0]["result"]["disposition"] == "no_quiet_spell"
    await room.say("thanks")
    assert (await room.goes_quiet())[1]["result"]["disposition"] == "no_quiet_spell"
    await room.say("another day", after=QUIET + 1)
    await room.goes_quiet()
    assert model.invocations == 1, "a new spell has its look"


async def test_no_look_while_a_turn_holds_the_room(world):
    model = Looks("Unwanted")
    room = _live(world, model)
    await room.say("anybody there?")
    assert await room.nora.runner._slots.try_acquire(("signal", GROUP)) is not None
    (look,) = await room.goes_quiet()
    assert (look["state"], look["result"]["disposition"]) == ("intentional_skip", "room_busy")
    assert model.invocations == 0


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
    assert looks[0]["state"] == "intentional_skip" and room.nora.sink.sent == []
    deeds = {row["graph_id"] for row in await room.items(GRAPH_DEED)}
    after = {row["graph_id"] for row in await room.items(GRAPH_STIMULUS)}
    assert not deeds & (after - before), "a look that said nothing wakes nothing"
    model.said = "Good"
    assert (await room.goes_quiet())[1]["result"]["disposition"] == "message_send"



async def _attempts(room: Room) -> list[Any]:
    """What is on record of a try to speak: Nora's lines, her acts and the failures she woke for."""
    return [
        *(row for row in await room.items(MESSAGES) if row["is_nora"]),
        *await room.items(NORA_ACT),
        *(row for row in await room.items(GRAPH_STIMULUS) if row["kind"] == "failed_act"),
    ]


async def test_a_message_that_is_accepted_and_not_yet_written_counts_as_spoken(world):
    room = _live(world, Looks())
    model = room.nora.model

    async def somebody_speaks():
        model.meanwhile = None
        await room.accept("found it already")

    await room.say("where is my fixture?")
    model.said, model.meanwhile = "With Other", somebody_speaks
    (look, _) = await room.goes_quiet()
    assert look["state"] == "intentional_skip" and room.nora.sink.sent == []
    assert await _attempts(room) == [], "asked before anything is written down as well"

    before = model.invocations
    await room.accept("and my other one?")
    looks = await room.goes_quiet()
    assert looks[1]["result"]["disposition"] == "no_quiet_spell" and model.invocations == before


def _into_a_call(room: Room) -> dict[str, Any]:
    """The last message, edited to call Nora."""
    return {"text": "nora where is my fixture?",
            "edit_of": EditTarget(message_id=f"m{room.at}", sent_ts=room.at)}


async def _is_written(room: Room) -> None:
    """The intake has done all it has; the turns it opened wait."""
    while (work := await room.nora.runner._claim_next(frozenset({"ingest"}))) is not None:
        await room.nora.runner._execute(work)


@pytest.mark.parametrize("turn_waits", [False, True], ids=["edit waits", "turn waits"])
@pytest.mark.parametrize("during", [False, True], ids=["before the look", "during the look"])
async def test_a_message_edited_into_a_call_is_answered_once_and_not_looked_at(
    world, turn_waits, during,
):
    model = Looks("With Other")
    room = _live(world, model)
    runner = room.nora.runner

    async def edited():
        model.meanwhile = None
        await room.accept(**_into_a_call(room))
        if turn_waits:
            await _is_written(room)

    await room.say("where is my fixture?")
    if during:
        model.meanwhile = edited
    else:
        await edited()
    (row,) = await room.rows()
    await due(world, row["id"])
    await runner._execute(await runner._claim_next(frozenset({QUIET_LOOK})))
    (look,) = await room.rows()
    assert look["state"] == "intentional_skip" and room.nora.sink.sent == []
    assert model.owed == [False] * during
    await room.work()
    assert len(room.nora.sink.sent) == 1 and model.owed[during:] == [True]


async def test_a_spell_with_a_message_that_became_a_call_has_no_look(world):
    model = Looks(prose="")
    room = _live(world, model)
    await room.say("where is my fixture?")
    await room.say(**_into_a_call(room))
    assert model.owed == [True] and room.nora.sink.sent == [], "she left it unanswered"
    (look,) = await room.goes_quiet()
    assert look["result"]["disposition"] == "no_quiet_spell" and model.owed == [True]


async def test_an_older_message_that_became_a_call_leaves_the_look_at_a_later_talk(world):
    model = Looks(prose="")
    room = _live(world, model)
    await room.say("where is my fixture?")
    called = _into_a_call(room)
    await room.say("a lazy evening", after=QUIET + 1)
    await room.say(**called)
    _, look = await room.goes_quiet()
    assert look["result"]["disposition"] == "silent" and model.owed == [True, False]


async def test_an_edit_that_calls_nobody_leaves_the_look(world):
    room = _live(world, Looks("With Other"))
    await room.say("where is my fixtur?")
    await room.say("where is my fixture?", edit_of=EditTarget(
        message_id=f"m{room.at}", sent_ts=room.at))
    (look,) = await room.goes_quiet()
    assert look["result"]["disposition"] == "message_send"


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
    (ended,) = await room.rows()
    assert (ended["state"], ended["result"]["disposition"]) == ("intentional_skip", "broken_off")
    async with world.engine.connect() as conn:
        [call] = await conn.scalars(sa.select(BRIDGE_WORK.c.id).where(BRIDGE_WORK.c.kind == "turn"))
    await due(world, call)
    await room.work()
    assert (await turn_row(world, call))["result"]["disposition"] == "message_send"
    assert [text for _, text in room.nora.sink.sent] == ["With Other"]
    assert model.invocations == 2 and await room.rows() == [ended]


async def _dies(world: World, work_id: int) -> None:
    """The process that had the look stopped: its hold on the room and its lease have run out."""
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ROOM_HOLD).where(
            ROOM_HOLD.c.room == room_key("signal", GROUP),
        ).values(held_until=sa.func.now() - sa.text("interval '1 second'")))
    await due(world, work_id, lease=True)


@pytest.mark.parametrize("dies", ["while it waits", "before the model answers", "after it spoke"])
async def test_a_look_that_waited_is_taken_after_a_restart_and_one_begun_has_ended(world, dies):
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
    waited = dies == "while it waits"
    assert [text for _, text in sent] == ([] if dies == "before the model answers"
                                          else ["With Other"])
    assert row["state"] == ("done" if waited else "intentional_skip")
    assert heir.nora.model.invocations == waited


async def _nothing(*_args: Any, **_more: Any) -> None:
    """A process that is gone writes nothing."""


async def test_a_call_right_after_a_look_is_answered(world):
    room = _live(world, Looks("Evening"))
    await room.say("a lazy evening")
    await room.goes_quiet()
    await room.say("nora are you there?")
    assert len(room.nora.sink.sent) == 2


async def test_a_look_is_void_when_its_message_is_gone(world):
    model = Looks("Unwanted")
    room = _live(world, model)
    await room.say("forget this")
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).values(hidden_at=room.at))
    assert (await room.goes_quiet())[0]["result"]["disposition"] == "no_quiet_spell"
    assert model.invocations == 0


async def test_a_look_answers_nobody_so_nobody_is_asked_about_as_its_asker(world):
    room = _live(world, Looks("Evening"))
    await room.say("a lazy evening")

    async def refused(**_):
        raise AssertionError("no one asked for this turn")

    room.nora.runner._engagement._access.permitted = refused
    assert (await room.goes_quiet())[0]["result"]["disposition"] == "message_send"


async def test_what_only_the_last_speaker_may_see_is_not_shown_in_a_look(world):
    """A room without a list of its people: a document there is open to its maker alone."""
    world.policy = _policy(world, persons=None)
    store, asked = FakeDocumentStore(), []
    await store.create(
        document_id=uuid4(), platform="signal", conversation_id=GROUP, created_by=PERSON,
        revision=RevisionIn(title="A surprise for Other", spec={}, text="", sha256="a" * 64,
                            media=(), written_by="tag:generated"))

    async def jobs(*, person_id, **_):
        asked.append(person_id)

    async def cleared(*_):
        return None, None

    model = Looks(prose="")
    room = _live(world, model)
    context = room.nora.runner._engagement._context
    context._documents_reader = DocumentsContextReader(
        store=store, room_ids=lambda _platform, room: frozenset({room}), metrics=Metrics(),
        clock=lambda: datetime.now(UTC), readers=FakeDocumentReaders())
    context._subagents_reader, context._clearance = SimpleNamespace(read=jobs), cleared
    await room.say("a lazy evening")
    await room.goes_quiet()
    await room.say("nora what is new?")
    look, call = (shown["prompt"] for shown in model.shown)
    assert "A surprise for Other" in call and "A surprise for Other" not in look
    assert asked == [None, PERSON]
    assert f'<message_to_consider sender_id="{PERSON}"' in look, "who said it is told as before"


async def test_a_look_that_fails_has_ended(world):
    class Fails(Looks):
        async def invoke(self, **kwargs):
            self.invocations += 1
            raise RuntimeError("generated model fault")

    room = _live(world, Fails())
    await room.say("anybody there?")
    before = await room.items(GRAPH_STIMULUS)
    for _ in range(3):
        (look,) = await room.goes_quiet()
    assert look["state"] == "intentional_skip" and room.nora.sink.sent == []
    assert room.nora.model.invocations == 1 and await room.items(GRAPH_STIMULUS) == before


@pytest.mark.parametrize("while_", ["the recipients are looked up", "the text is composed"])
@pytest.mark.parametrize("said", ["it is found", "nora where is it?"], ids=["word", "call"])
async def test_the_last_question_before_a_send_is_whether_somebody_spoke(
    world, monkeypatch, while_, said,
):
    room = _live(world, Looks("With Other"))
    engagement = room.nora.runner._engagement
    spoken = []

    async def somebody_speaks():
        if not spoken:
            spoken.append(said)
            await room.accept(said)

    if while_ == "the recipients are looked up":
        here = engagement._sending.here

        async def looked_up(*args):
            answer = await here(*args)
            await somebody_speaks()
            return answer
        monkeypatch.setattr(engagement._sending, "here", looked_up)
    else:
        composer = turn.outbound_composer

        def composing(**known):
            made = composer(**known)

            async def compose(styled):
                await somebody_speaks()
                return await made.compose(styled)
            return SimpleNamespace(compose=compose)
        monkeypatch.setattr(turn, "outbound_composer", composing)
    await room.say("where is my fixture?")
    (row,) = await room.rows()
    await due(world, row["id"])
    before = await room.items(GRAPH_STIMULUS)
    await room.nora.runner._execute(await room.nora.runner._claim_next())
    assert spoken and room.nora.sink.sent == []
    assert await room.items(GRAPH_STIMULUS) == before, "what never left is no failure to repair"
    assert (await turn_row(world, row["id"]))["state"] == "intentional_skip"


@pytest.mark.parametrize("answers", [(False,), (True, False)], ids=["first", "last"])
@pytest.mark.parametrize("act", ["text", "reaction", "poll", "vote"])
async def test_every_way_to_speak_asks_that_question_twice_and_a_no_stands(world, act, answers):
    """The deliverer alone, on a hold that a look has: one place for all four."""
    asked, wire = [], []

    async def still():
        asked.append(act)
        return answers[len(asked) - 1]

    class Wire(SinkSender):
        async def react(self, **_):
            wire.append("reaction")

        async def poll(self, **_):
            wire.append("poll")

        async def vote(self, **_):
            wire.append("vote")

        async def send(self, **_):
            wire.append("text")

    room = _live(world, Looks())
    await room.say("which one?")
    [line] = await room.nora.store.recent(conversation_id=GROUP, limit=1)
    hold = RoomHold("generated", None)
    hold.still = still

    async def speak():
        deliverer = Deliverer(
            store=room.nora.store, adapter=Wire(),
            target=ConversationTarget("signal", GROUP, "group"),
            doctrine=world.doctrine.get(applies_to="tag"), canary="generated-canary",
            tag_id="generated-tag", nora_sender_id="generated-self", metrics=Metrics(),
            message_cap=3, audience="proactive")
        quote = OutboundQuote(author_id="a", ts=line.ts)
        for _ in range(2):
            await {
                "text": lambda: deliverer.deliver("This one"),
                "reaction": lambda: deliverer.react(emoji="👍", row=line, quote=quote),
                "poll": lambda: deliverer.poll(
                    question="Which?", options=("a", "b"), multiple=False),
                "vote": lambda: deliverer.vote(poll="generated", options=("a",)),
            }[act]()

    with contextlib.suppress(HoldLost, asyncio.CancelledError):
        await hold.run(speak())
    assert wire == [] and asked == [act] * len(answers)
    if answers == (False,):
        assert await _attempts(room) == []


async def test_a_reaction_on_its_way_is_no_speech(world):
    room = _live(world, Looks("With Other"))
    await room.say("where is my fixture?")
    await room.accept("", touch=Touch(kind="reaction", emoji="👍", target=EditTarget(
        message_id=f"m{room.at}", sent_ts=None)))
    (look,) = await room.goes_quiet()
    assert look["result"]["disposition"] == "message_send"


async def test_a_message_owes_one_look_by_the_queue_s_own_key(world):
    room = _live(world, Looks("With Other"))
    await room.say("where is my fixture?")
    (look,) = await room.goes_quiet()
    async with world.engine.begin() as conn:
        await world.bridge.enqueue_work(
            conn, event_id=look["event_id"], kind=QUIET_LOOK, ordinal=0, platform="signal",
            account_key="generated", conversation_id=GROUP, payload=look["payload"])
    assert await room.goes_quiet() == [look] and len(room.nora.sink.sent) == 1


async def test_two_quiet_rooms_take_one_worker_and_a_call_is_answered_meanwhile(world):
    goes_on = asyncio.Event()
    model = Looks(hold=goes_on)
    room = _live(world, model)
    await room.say("a lazy evening")
    await room.say("a lazy evening here too", where=SECOND)
    for row in await room.rows():
        await due(world, row["id"])
    queue = asyncio.create_task(room.nora.runner.run())
    try:
        await asyncio.wait_for(model.entered.wait(), 30)
        await room.accept("nora are you there?", where=SECOND)
        async with asyncio.timeout(30):
            while not room.nora.sink.sent:  # noqa: ASYNC110 — the queue tells nobody
                await asyncio.sleep(0.05)
        assert sorted(model.owed) == [False, True], "one look at a time, and the call beside it"
        goes_on.set()
        async with asyncio.timeout(30):
            while not {row["state"] for row in await room.rows()} <= {  # noqa: ASYNC110 — nor of this
                    "done", "intentional_skip"}:
                await asyncio.sleep(0.05)
    finally:
        goes_on.set()
        room.nora.runner.stop()
        await asyncio.gather(queue, return_exceptions=True)
    first, second = await room.rows()
    assert first["result"]["disposition"] == "silent"
    assert second["result"]["disposition"] == "no_quiet_spell", "she was called there meanwhile"


async def test_a_private_note_alone_ends_a_look_and_no_other_turn(world):
    note = {"handoff_note": "They are fine without me."}
    room = _live(world, Looks(note))
    await room.say("a lazy evening")
    before = await room.items(GRAPH_STIMULUS)
    (look,) = await room.goes_quiet()
    kept = {row["output_kind"]: row for row in await room.items(NORA_PASS_OUTPUT)}
    assert look["result"]["disposition"] == "silent" and room.nora.sink.sent == []
    assert kept["handoff_note"]["content"]["text"] == note["handoff_note"]
    assert kept["silence"]["silence_reason"] is None
    assert await room.items(GRAPH_STIMULUS) == before

    await room.say("nora are you there?", after=QUIET + 1)
    notes = [row for row in await room.items(NORA_PASS_OUTPUT)
             if row["output_kind"] == "handoff_note"]
    assert room.nora.sink.sent == [] and len(notes) == 1, "who called is owed an answer"
