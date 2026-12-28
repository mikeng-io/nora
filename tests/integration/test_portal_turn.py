"""An owed portal turn on real Postgres, run by the real runner, pipeline and deliverer with a
scripted model (docs/design/web/chat.md «One conversation»): it answers once, as the next line of
its room, and survives its process dying at each point; nothing waits for ever and nothing waiting
spends an attempt. Generated placeholders."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.conversation.adapters.tools import replies
from nora.domain.lineage import PORTAL
from nora.domain.ports import OutboundAttachment
from nora.domain.room_hold import CURRENT_HOLD
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.act_store import SqlActStore
from tests.integration.portal_world import (
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    died,
    due,
    leaks,
    owe,
    policy,
    portal_lines,
    process,
    reply_acts,
    turn_row,
)

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000  # in the past: a turn reads lines said before it


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    try:
        yield built
    finally:
        await built.engine.dispose()


@pytest.fixture(autouse=True)
async def stays_private(world, caplog, exported_spans) -> AsyncIterator[None]:
    """Over every turn here: no log, metric label or span names the person, the room, an id or
    the text of a `dm` turn."""
    caplog.set_level(logging.DEBUG)
    yield
    spans = exported_spans.get_finished_spans()
    records = caplog.get_records("call")
    logs = "\n".join(logging.Formatter("%(name)s %(message)s").format(r) for r in records)
    assert "tag start" in logs or "direct_denied" in str(spans) or not any(
        m.get("nora_engagement_outcomes_total") for m in world.metrics)  # never vacuous
    assert any(span.name == "engagement.turn" for span in spans) or "tag start" not in logs
    assert leaks(world, logs, spans) == []


async def test_an_owed_portal_turn_answers_once_in_its_room_and_nowhere_else(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, Echo())
    try:
        assert (await nora.run_next()).id == turn_id
        assert await nora.run_next() is None
    finally:
        await nora.close()

    asked, answer = await portal_lines(world)
    assert nora.model.invocations == 1
    assert (answer["is_nora"], answer["body"]) == (1, "reply-to-Fixture question")
    assert answer["delivery_status"] == "sent" and answer["id"] > asked["id"]
    assert answer["platform_message_id"] == f"turn:{turn_id}:0"
    # Her line is its person's, and no one else's: owned by them, in their portal room alone.
    assert answer["direct_owner"] == PERSON and answer["unit"] == UNIT
    assert await portal_lines(world, OTHER) == []
    assert nora.sink.sent == []  # no adapter carried it
    async with world.engine.connect() as conn:
        others = (await conn.execute(sa.select(sa.func.count()).select_from(MESSAGES).where(
            MESSAGES.c.platform != PORTAL))).scalar_one()
        deeds = (await conn.execute(sa.select(GRAPH_DEED.c.outcome, GRAPH_DEED.c.needs_answer)
                                    .where(GRAPH_DEED.c.unit == UNIT))).all()
    assert others == 0  # the accounts room, and every other room, stays empty
    row = await turn_row(world, turn_id)
    assert row["state"] == "done" and row["attempts"] == 1
    assert await reply_acts(world, row["payload"]["tag_id"]) == ["done"]
    # A turn that only answered leaves no deed; one whose reply failed always leaves one.
    assert deeds == []


def _said(lines: list[dict]) -> list[tuple[str, str]]:
    return [(line["body"], line["delivery_status"]) for line in lines]


class _DiesObserving(SqlActStore):
    """Its process stops after her line, before the reply's act records its outcome."""

    reached: asyncio.Event

    async def observe(self, act, outcome) -> None:
        if act.identity.executor == "platform.reply":
            self.reached.set()
            await asyncio.Event().wait()
        await super().observe(act, outcome)


class _DiesReserved(SqlActStore):
    """Its process stops once the reply's act is reserved, before her line is written."""

    reached: asyncio.Event

    async def reserve(self, act) -> bool:
        reserved = await super().reserve(act)
        if act.identity.executor == "platform.reply":
            self.reached.set()
            await asyncio.Event().wait()
        return reserved


class _DiesClosing(SqlBridgeStore):
    """Its process stops after the act's outcome, before the turn is closed."""

    def __init__(self, engine, reached: asyncio.Event) -> None:
        super().__init__(engine)
        self.reached = reached

    async def finish_work(self, conn, work_id, *, state, **more) -> bool:
        if state == "done":
            self.reached.set()
            await asyncio.Event().wait()
        return await super().finish_work(conn, work_id, state=state, **more)


async def test_a_turn_whose_process_died_before_the_model_call_is_reclaimed_and_answers(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    dead = process(world, Echo())
    assert (await dead.runner._claim_next(frozenset({"turn"}))).id == turn_id  # then it died
    await died(world, dead, turn_id)
    nora = process(world, Echo())
    try:
        assert (await nora.run_next()).id == turn_id
    finally:
        await nora.close()
    assert _said(await portal_lines(world)) == [
        ("Fixture question", "sent"), ("reply-to-Fixture question", "sent")]
    assert (dead.model.invocations, nora.model.invocations) == (0, 1)
    assert (await turn_row(world, turn_id))["state"] == "done"


async def test_a_turn_whose_process_died_between_the_act_and_her_line_still_answers_once(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    reached = asyncio.Event()
    dead = process(world, Echo(), acts=type("Dies", (_DiesReserved,), {"reached": reached}))
    running = asyncio.create_task(dead.run_next())
    nora = process(world, Echo())
    try:
        await asyncio.wait_for(reached.wait(), timeout=30)
        await died(world, dead, turn_id)
        assert _said(await portal_lines(world)) == [("Fixture question", "sent")]
        assert (await nora.run_next()).id == turn_id
        lines = await portal_lines(world)
        row = await turn_row(world, turn_id)
        acts = await reply_acts(world, row["payload"]["tag_id"])
    finally:
        running.cancel()
        with contextlib.suppress(BaseException):
            await running
        await dead.close()
        await nora.close()
    assert _said(lines) == [("Fixture question", "sent"), ("reply-to-Fixture question", "sent")]
    assert acts == ["done"] and row["state"] == "done"


@pytest.mark.parametrize("dies", ["after her line", "after the act's outcome"])
async def test_a_turn_whose_process_died_after_her_line_ends_with_one_line_and_its_act_done(
    world, dies,
):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    reached = asyncio.Event()
    if dies == "after her line":
        acts = type("Dies", (_DiesObserving,), {"reached": reached})
        dead = process(world, Echo(), acts=acts)
    else:
        dead = process(world, Echo(), bridge=_DiesClosing(world.engine, reached))
    running = asyncio.create_task(dead.run_next())
    nora = process(world, Echo())
    try:
        await asyncio.wait_for(reached.wait(), timeout=30)
        await died(world, dead, turn_id)
        assert (await nora.run_next()).id == turn_id
        lines = await portal_lines(world)
        row = await turn_row(world, turn_id)
        acts_done = await reply_acts(world, row["payload"]["tag_id"])
    finally:
        running.cancel()
        with contextlib.suppress(BaseException):
            await running
        await dead.close()
        await nora.close()
    assert _said(lines) == [("Fixture question", "sent"), ("reply-to-Fixture question", "sent")]
    assert (dead.model.invocations, nora.model.invocations) == (1, 0)  # no second model call
    assert acts_done == ["done"]
    assert row["state"] == "done" and row["result"]["disposition"] == "answered"


class _ObservesLater(SqlActStore):
    """The act's outcome cannot be recorded while `down`."""

    down = True

    async def observe(self, act, outcome) -> None:
        if self.down and act.identity.executor == "platform.reply":
            raise ConnectionError("act store unreachable")
        await super().observe(act, outcome)


async def test_a_turn_is_not_closed_before_its_written_lines_act_is_settled(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    reached = asyncio.Event()
    dead = process(world, Echo(), acts=type("Dies", (_DiesObserving,), {"reached": reached}))
    running = asyncio.create_task(dead.run_next())
    acts = type("Later", (_ObservesLater,), {})
    nora = process(world, Echo(), acts=acts)
    try:
        await asyncio.wait_for(reached.wait(), timeout=30)
        await died(world, dead, turn_id)
        await nora.run_next()
        unsettled = await turn_row(world, turn_id)
        acts.down = False
        await due(world, turn_id)
        await nora.run_next()
    finally:
        running.cancel()
        with contextlib.suppress(BaseException):
            await running
        await dead.close()
        await nora.close()
    assert unsettled["state"] == "retryable_failure"
    row = await turn_row(world, turn_id)
    assert row["state"] == "done" and nora.model.invocations == 0
    assert await reply_acts(world, row["payload"]["tag_id"]) == ["done"]
    assert len(await portal_lines(world)) == 2


class _StallsOnce(SqlActStore):
    """The process freezes past its hold on the room once a reply's act is reserved."""

    stalled = False

    async def reserve(self, act):
        reserved = await super().reserve(act)
        if not self.stalled:
            self.stalled, CURRENT_HOLD.get()._valid_until = True, 0.0
        return reserved


async def test_a_reply_that_stalled_past_its_hold_is_written_by_the_turn_run_again(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, Echo(), acts=_StallsOnce)
    try:
        await nora.run_next()
        assert _said(await portal_lines(world)) == [("Fixture question", "sent")]
        await due(world, turn_id)
        assert (await nora.run_next()).id == turn_id
    finally:
        await nora.close()
    row = await turn_row(world, turn_id)
    assert _said(await portal_lines(world)) == [
        ("Fixture question", "sent"), ("reply-to-Fixture question", "sent")]
    assert row["state"] == "done" and row["result"]["disposition"] == "message_send"
    assert await reply_acts(world, row["payload"]["tag_id"]) == ["done"]


async def test_a_reply_whose_room_has_no_readable_holder_is_not_written(world):
    """Nobody could read it, so it is not recorded as answered."""
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, Echo())

    async def unread(_platform: str, _address: str) -> str | None:
        raise ConnectionError("holder unreachable")

    nora.store._direct_owner = unread
    try:
        assert (await nora.run_next()).id == turn_id
    finally:
        await nora.close()
    assert nora.model.invocations == 1
    assert [line["is_nora"] for line in await portal_lines(world)] == [0]
    row = await turn_row(world, turn_id)
    assert row["result"]["disposition"] == "vetoed"
    assert "done" not in await reply_acts(world, row["payload"]["tag_id"])


async def test_a_turn_ends_without_a_model_call_or_a_line_when_direct_was_taken_away(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    world.policy = policy(direct=frozenset({OTHER}))
    nora = process(world, Echo())
    try:
        assert (await nora.run_next()).id == turn_id
    finally:
        await nora.close()
    assert nora.model.invocations == 0
    assert [line["is_nora"] for line in await portal_lines(world)] == [0]
    row = await turn_row(world, turn_id)
    assert row["state"] == "intentional_skip" and row["result"]["admission"] == "direct_denied"


class _Unreachable:
    """`direct` cannot be asked `outage` times, then the real access answers."""

    def __init__(self, access, outage: int) -> None:
        self._access, self.outage = access, outage

    def __getattr__(self, name: str):
        return getattr(self._access, name)

    async def check(self, **kwargs):
        if self.outage:
            self.outage -= 1
            raise ConnectionError("access unreachable")
        return await self._access.check(**kwargs)


class _FailsOnce(Echo):
    """One real error in the model call, then it answers."""

    failed = False

    async def invoke(self, **kwargs):
        if not self.failed:
            self.failed = True
            self.invocations += 1
            raise RuntimeError("model unreachable")
        return await super().invoke(**kwargs)


@pytest.mark.parametrize("waits_for", ["direct", "the room's slot"])
async def test_a_turn_that_waits_more_than_five_times_still_runs_and_survives_one_error(
    world, waits_for,
):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    access = _Unreachable(world.access(), 6 if waits_for == "direct" else 0)
    nora = process(world, _FailsOnce(), access=access)
    room = (PORTAL, PERSON)
    if waits_for == "the room's slot":
        assert await nora.runner._slots.try_acquire(room)  # another of the room's turns holds it
    try:
        for _ in range(6):
            assert (await nora.run_next()).id == turn_id
            assert (await turn_row(world, turn_id))["attempts"] == 0  # waiting spends none
            await due(world, turn_id)
        await nora.runner._slots.release_and_dispatch(room)
        await nora.run_next()  # the model fails once: an attempt, not the end
        failed = await turn_row(world, turn_id)
        await due(world, turn_id)
        await nora.run_next()
    finally:
        await nora.close()
    assert nora.model.invocations == 2
    assert (failed["state"], failed["attempts"]) == ("retryable_failure", 1)
    row = await turn_row(world, turn_id)
    assert (row["state"], row["attempts"]) == ("done", 2)
    assert [line["body"] for line in await portal_lines(world)] == [
        "Fixture question", "reply-to-Fixture question"]


async def test_three_quick_messages_have_three_turns_one_at_a_time_in_order(world):
    turns = [await owe(world, f"Fixture {n}", at_ms=MS + n) for n in (1, 2, 3)]
    hold = asyncio.Event()
    first, later = process(world, Echo(hold=hold)), process(world, Echo())
    running = asyncio.create_task(first.run_next())
    try:
        await asyncio.wait_for(first.model.entered.wait(), timeout=30)
        assert await later.run_next() is None  # the room's next turn waits for the first
        hold.set()
        assert (await running).id == turns[0]
        assert [(await later.run_next()).id for _ in range(2)] == turns[1:]
    finally:
        await first.close()
        await later.close()
    replies = [line["body"] for line in await portal_lines(world) if line["is_nora"]]
    assert replies == ["reply-to-Fixture 1", "reply-to-Fixture 2", "reply-to-Fixture 3"]
    # Each turn saw the answers before it: one at a time, in the order they were recorded.
    assert "reply-to-Fixture 1" in later.model.shown[0]["prompt"]
    assert "reply-to-Fixture 2" in later.model.shown[1]["prompt"]
    for turn in turns:
        assert (await turn_row(world, turn))["state"] == "done"


async def test_two_peoples_turns_do_not_wait_for_each_other(world):
    mine = await owe(world, "Fixture mine", at_ms=MS)
    theirs = await owe(world, "Fixture theirs", person=OTHER, at_ms=MS + 1)
    hold = asyncio.Event()
    first, other = process(world, Echo(hold=hold)), process(world, Echo())
    running = asyncio.create_task(first.run_next())
    try:
        await asyncio.wait_for(first.model.entered.wait(), timeout=30)
        assert (await other.run_next()).id == theirs  # while mine is still running
        hold.set()
        assert (await running).id == mine
    finally:
        await first.close()
        await other.close()
    assert [line["body"] for line in await portal_lines(world, OTHER) if line["is_nora"]] == [
        "reply-to-Fixture theirs"]


GIF = SimpleNamespace(
    mode="after", query="fixture", candidate=SimpleNamespace(provider="giphy", id="fixture-gif"),
    attachment=OutboundAttachment(b"GIF89a", "image/gif", "fixture.gif"))
HEADS_UP = {"text": "Fixture one moment", "heads_up": True}
ANSWER = {"text": "Fixture answer"}


class _Scripted(Echo):
    """Each call takes the next script: says its lines (the arguments of `message_send`), then
    fails, or stops where it stands once `reached` is set. Past its scripts, it answers."""

    def __init__(self, *scripts: tuple[tuple[dict, ...], str]) -> None:
        super().__init__()
        self.scripts, self.reached = list(scripts), asyncio.Event()

    async def invoke(self, *, tools, guard, ctx, **kwargs):
        if not self.scripts:
            return await super().invoke(tools=tools, guard=guard, ctx=ctx, **kwargs)
        self.invocations += 1
        lines, then = self.scripts.pop(0)
        send = {t.tool_name: t for t in tools}["message_send"]
        for arguments in lines:
            assert (await send(**arguments))["status"] == "ok"
            guard.record("message_send")
        if then == "dies":
            self.reached.set()
            await asyncio.Event().wait()
        raise RuntimeError("model unreachable")


async def _runs_again(world, turn_id: int, said: tuple[dict, ...], then: str) -> list[Echo]:
    """The models that ran the turn: first `said` then a failure or a death, then once more."""
    first = process(world, _Scripted((said, then)))
    if then == "fails":
        try:
            await first.run_next()
            assert (await turn_row(world, turn_id))["state"] == "retryable_failure"
            await due(world, turn_id)
            assert (await first.run_next()).id == turn_id
        finally:
            await first.close()
        return [first.model]
    running = asyncio.create_task(first.run_next())
    again = process(world, Echo())
    try:
        await asyncio.wait_for(first.model.reached.wait(), timeout=30)
        await died(world, first, turn_id)
        assert (await again.run_next()).id == turn_id
    finally:
        running.cancel()
        with contextlib.suppress(BaseException):
            await running
        await first.close()
        await again.close()
    return [first.model, again.model]


@pytest.mark.parametrize("then", ["fails", "dies"])
async def test_a_heads_up_alone_leaves_the_turn_owed_so_it_runs_again_and_answers(world, then):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    models = await _runs_again(world, turn_id, (HEADS_UP,), then)
    lines = await portal_lines(world)
    row = await turn_row(world, turn_id)
    assert sum(model.invocations for model in models) == 2
    assert _said(lines) == [("Fixture question", "sent"), ("Fixture one moment", "sent"),
                            ("reply-to-Fixture question", "sent")]
    # The rerun numbers its line after the heads-up, and saw it as a line of the room.
    assert [line["platform_message_id"] for line in lines[1:]] == [
        f"turn:{turn_id}:0", f"turn:{turn_id}:1"]
    assert "Fixture one moment" in models[-1].shown[-1]["prompt"]
    assert await reply_acts(world, row["payload"]["tag_id"]) == ["done", "done"]
    assert row["state"] == "done" and row["result"]["disposition"] == "message_send"


@pytest.mark.parametrize("then", ["fails", "dies"])
@pytest.mark.parametrize("said", [(ANSWER,), (HEADS_UP, ANSWER), ({**ANSWER, "more": True},)],
                         ids=["answer", "heads-up and answer", "answer with more"])
async def test_a_turn_that_answered_and_then_failed_ends_answered_without_a_model_call(
    world, said, then,
):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    models = await _runs_again(world, turn_id, said, then)
    lines = await portal_lines(world)
    row = await turn_row(world, turn_id)
    assert sum(model.invocations for model in models) == 1
    assert _said(lines) == [("Fixture question", "sent")] + [
        (line["text"], "sent") for line in said]
    assert await reply_acts(world, row["payload"]["tag_id"]) == ["done"] * len(said)
    assert row["state"] == "done" and row["result"]["disposition"] == "answered"


async def test_a_message_forgotten_while_its_turn_waits_is_not_answered(world):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, _Scripted(((), "fails"), ((ANSWER,), "fails")))
    try:
        await nora.run_next()
        row = await turn_row(world, turn_id)
        assert row["state"] == "retryable_failure"
        assert await nora.store.hide_message(
            message_id=row["payload"]["message_row_id"], now_ms=MS)
        await due(world, turn_id)
        await nora.run_next()
    finally:
        await nora.close()
    row = await turn_row(world, turn_id)
    assert (row["state"], row["result"]["admission"]) == ("intentional_skip", "message_deleted")
    assert nora.model.invocations == 1


async def test_a_heads_up_then_failures_to_the_last_attempt_end_the_turn_failed_not_answered(
    world,
):
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    nora = process(world, _Scripted(((HEADS_UP,), "fails"), *[((), "fails")] * 9))
    try:
        while await nora.run_next() is not None:
            await due(world, turn_id)
    finally:
        await nora.close()
    row = await turn_row(world, turn_id)
    assert row["state"] == "failed_retained"
    assert nora.model.invocations == row["attempts"] > 1  # every claim called the model
    assert _said(await portal_lines(world)) == [
        ("Fixture question", "sent"), ("Fixture one moment", "sent")]


@pytest.mark.parametrize("then", ["fails", "dies"])
async def test_a_heads_up_and_a_gif_that_cannot_be_kept_leave_the_rerun_its_line(
    world, monkeypatch, then,
):
    asked = []

    def react_once(deps):
        async def react(clean):
            asked.append(clean)
            return (GIF, GIF.attachment) if len(asked) == 1 else (None, None)
        return react

    monkeypatch.setattr(replies, "_make__react", react_once)
    turn_id = await owe(world, "Fixture question", at_ms=MS)
    said = {"text": "Fixture one moment while this is looked up", "heads_up": True}
    models = await _runs_again(world, turn_id, (said,), then)
    lines = await portal_lines(world)
    assert asked[0] == said["text"]
    assert sum(model.invocations for model in models) == 2
    assert _said(lines) == [("Fixture question", "sent"), (said["text"], "sent"),
                            ("reply-to-Fixture question", "sent")]
    assert (await turn_row(world, turn_id))["result"]["disposition"] == "message_send"
