"""Where the answer a person's portal message is owed stands, read with the message on real Postgres
through the real door and real portal turns with a scripted model (docs/design/web/chat.md «While
she works»): waiting, working, answered or ended, never why, and unknown when it cannot be read.
Generated placeholders."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.api import encode_cursor
from nora.domain.lineage import PORTAL
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace
from nora.infra.sql import transcript_history
from nora.infra.sql.schema import BRIDGE_WORK, DEPLOY_REVISION, MESSAGE_DELETE, MESSAGES
from tests.integration.portal_world import (
    FORMER,
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    due,
    owe_on,
    policy,
    process,
    turn_row,
)
from tests.integration.test_portal_reply import MS, Door, _store
from tests.integration.test_portal_reply import door as door
from tests.integration.test_portal_reply import stays_private as stays_private
from tests.integration.test_portal_reply import world as world
from tests.integration.test_portal_turn import HEADS_UP, _Scripted

pytestmark = pytest.mark.integration


class _Silent(Echo):
    """Ends its turn having said nothing: her choice of silence."""

    async def invoke(self, *, tools, guard, ctx, **kwargs):
        self.invocations += 1
        return "end_turn", "", TagTrace(
            tag_id=ctx.tag_id, conversation_id=ctx.message.conversation_id,
            messages=(), transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=0)


async def run(world: World, model: Echo) -> None:
    """One process runs the next turn due with `model`."""
    nora = process(world, model)
    try:
        assert await nora.run_next() is not None
    finally:
        await nora.close()


async def states(door: Door) -> list[tuple[str, str]]:
    """The person's portal lines, oldest first, each with its answer's state."""
    lines = await door.lines()
    assert all(m["answer"] is None for m in lines if m["author"] == "nora")
    return [(m["text"], m["answer"]["state"]) for m in reversed(lines) if m["author"] == "person"]


async def newest_turn(world: World) -> int:
    async with world.engine.connect() as conn:
        return int((await conn.execute(sa.select(sa.func.max(BRIDGE_WORK.c.id)))).scalar_one())


# --- done when 1 -------------------------------------------------------------


async def test_a_message_waits_then_is_worked_on_then_answered_and_each_has_its_own(world, door):
    for text in ("Fixture one", "Fixture two", "Fixture three"):
        assert (await door.send(text))[1]["outcome"] == "complete"
    waiting = await states(door)
    await run(world, Echo())
    hold = asyncio.Event()
    nora = process(world, Echo(hold=hold))
    running = asyncio.create_task(nora.run_next())
    try:
        await asyncio.wait_for(nora.model.entered.wait(), timeout=30)
        midway = await states(door)
        hold.set()
        await asyncio.wait_for(running, timeout=30)
    finally:
        running.cancel()
        with contextlib.suppress(BaseException):
            await running
        await nora.close()

    assert waiting == [("Fixture one", "waiting"), ("Fixture two", "waiting"),
                       ("Fixture three", "waiting")]
    assert midway == [("Fixture one", "answered"), ("Fixture two", "working"),
                      ("Fixture three", "waiting")]
    assert await states(door) == [("Fixture one", "answered"), ("Fixture two", "answered"),
                                  ("Fixture three", "waiting")]


async def _starts(world: World, model: str) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(DEPLOY_REVISION).values(
            started_at=datetime.now(UTC), manifest_status="ok", version="8.1.0",
            settings={"llm.model": model}))


async def test_without_a_model_a_message_waits_and_says_so_and_is_answered_once_she_has_one(
    world, door,
):
    async def told() -> list[tuple[str, str | None]]:
        lines = [m for m in reversed(await door.lines()) if m["author"] == "person"]
        return [(m["answer"]["state"], m["answer"]["waits_for"]) for m in lines]

    async def taken_up(times: int, **how: Any) -> Echo:
        nora = process(world, Echo(), **how)
        try:
            for _ in range(times):
                async with world.engine.begin() as conn:
                    await conn.execute(sa.update(BRIDGE_WORK).values(due_at=sa.func.now()))
                await nora.run_next()
        finally:
            await nora.close()
        return nora.model

    await _starts(world, "")
    for text in ("Fixture one", "Fixture two"):
        await door.send(text)
    silent = await taken_up(8, has_model=False)  # more often than a turn that fails is tried
    assert (silent.invocations, await told()) == (0, [("waiting", "model"), ("waiting", None)])
    assert (await turn_row(world, await newest_turn(world) - 1))["attempts"] == 0

    await _starts(world, "talker")  # she has one now, and has not come to it yet
    assert await told() == [("waiting", None)] * 2
    await taken_up(2)
    assert await told() == [("answered", None)] * 2


# --- done when 2 -------------------------------------------------------------


async def _last_attempt_fails(world: World) -> None:
    async with world.engine.begin() as conn:  # this claim finds every attempt spent
        await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == await newest_turn(world)).values(attempts=5))
    await run(world, _Scripted(((), "fails")))


async def _direct_lost(world: World) -> None:
    world.policy = policy(direct=frozenset({OTHER}))  # the door keeps the access it was given
    await run(world, Echo())


ENDS: dict[str, Any] = {
    "silent": lambda world: run(world, _Silent()),
    "refused": lambda world: run(world, Echo(texts=("here it is: sk-" + "fixture" * 3,),
                                              guarded=False)),
    "failed": _last_attempt_fails,
    "direct lost": _direct_lost,
}


async def test_silence_a_refusal_a_last_failure_and_a_lost_direct_read_alike_as_ended(world, door):
    rows = []
    for end in ENDS.values():  # the lost `direct` last: it holds for every turn after it
        await door.send("Fixture question")
        await end(world)
        rows.append(await turn_row(world, await newest_turn(world)))
    lines = await door.lines()

    assert [(r["state"], (r["result"] or {}).get("disposition")) for r in rows] == [
        ("done", "silent"), ("done", "vetoed"), ("failed_retained", "llm_error"),
        ("intentional_skip", None)]
    assert [m["author"] for m in lines] == ["person"] * 4  # no line of hers came
    alike = [{k: v for k, v in m.items() if k not in ("id", "sent_at")} for m in lines]
    assert alike == [alike[0]] * 4
    assert alike[0]["answer"] == {"state": "ended", "step": None, "waits_for": None}


# --- done when 3 -------------------------------------------------------------


async def test_a_heads_up_then_a_failure_tried_again_is_waiting(world, door):
    await door.send("Fixture question")
    nora = process(world, _Scripted(((HEADS_UP,), "fails")))
    try:
        await nora.run_next()
    finally:
        await nora.close()

    assert (await turn_row(world, await newest_turn(world)))["state"] == "retryable_failure"
    assert await states(door) == [("Fixture question", "waiting")]


async def test_a_heads_up_and_nothing_more_ends_done_and_reads_ended(world, door):
    await door.send("Fixture question")
    await run(world, Echo(texts=(HEADS_UP,)))

    row = await turn_row(world, await newest_turn(world))
    # The turn counts the heads-up as a send; only her line says it does not answer.
    assert row["state"] == "done" and row["result"]["disposition"] == "message_send"
    assert [m["text"] for m in await door.lines()] == [HEADS_UP["text"], "Fixture question"]
    assert await states(door) == [("Fixture question", "ended")]


# --- done when 4 -------------------------------------------------------------


async def test_a_running_turn_whose_lease_has_passed_is_waiting(world, door):
    await door.send("Fixture question")
    hold = asyncio.Event()
    nora = process(world, Echo(hold=hold))
    running = asyncio.create_task(nora.run_next())
    try:
        await asyncio.wait_for(nora.model.entered.wait(), timeout=30)
        live = await states(door)
        await due(world, await newest_turn(world), lease=True)
        passed = await states(door)
    finally:
        hold.set()
        running.cancel()
        with contextlib.suppress(BaseException):
            await running
        await nora.close()

    assert (live, passed) == ([("Fixture question", "working")], [("Fixture question", "waiting")])


# --- done when 5 -------------------------------------------------------------


async def test_a_message_written_under_a_former_id_has_its_state(world, door):
    operation = str(uuid4())
    world.operations.append(operation)
    await owe_on(_store(world, FORMER), world.bridge, "Fixture before", person=FORMER, at_ms=MS,
                 operation=operation, unit=UNIT)

    assert await states(door) == [("Fixture before", "waiting")]

    turn = await newest_turn(world)
    await _store(world, FORMER).append(
        message=NormalizedMessage(
            PORTAL, FORMER, "dm", "fixture-nora", None, MS + 1, "Fixture answer",
            {"message_id": f"turn:{turn}:0", "fulfils": True}, message_id=f"turn:{turn}:0",
            admitted_unit=UNIT),
        is_nora=True, delivery_status=DeliveryStatus.SENT, owner_required=True)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(BRIDGE_WORK).where(BRIDGE_WORK.c.id == turn).values(
            state="done"))

    assert await states(door) == [("Fixture before", "answered")]


async def test_another_persons_turn_naming_the_same_row_never_gives_one(world, door):
    _, body = await door.send("Fixture question")
    async with world.engine.begin() as conn:
        await world.bridge.enqueue_work(
            conn, event_id=None, kind="turn", ordinal=0, platform=PORTAL, account_key=PORTAL,
            conversation_id=OTHER, payload={"message_row_id": int(body["payload"]["subject"])})
        await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.conversation_id == OTHER).values(state="done"))

    assert await states(door) == [("Fixture question", "waiting")]


# --- what her lines tell ------------------------------------------------------


async def test_an_answer_is_found_past_the_page_and_one_taken_away_reads_as_an_end(world, door):
    await door.send("Fixture question")
    await run(world, Echo())
    hers = int((await door.lines())[0]["id"])
    async with world.engine.connect() as conn:
        at = await conn.scalar(sa.select(MESSAGES.c.ts).where(MESSAGES.c.id == hers))

    async def below(place: int) -> list[tuple[str, str]]:
        """The person's lines on the page under a cursor at `place`, each with its state."""
        cursor = encode_cursor({"v": 1, "t": place, "id": hers})
        return [(m["author"], (m["answer"] or {}).get("state")) for m in await door.lines(
            query=f"&cursor={cursor}")]

    older = await below(at)
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=hers, sender_id="fixture", ts=at))

    assert older == [("person", "answered")]  # her line is on the page before
    assert await below(at) == [("person", "ended")]
    assert await states(door) == [("Fixture question", "ended")]


# --- done when 6 -------------------------------------------------------------


async def test_a_turn_read_that_fails_keeps_the_lines_unknown_and_the_page_partial(world, door):
    await door.send("Fixture question")
    await run(world, Echo())
    door.turns.down = True

    read = await door.read()

    assert read["outcome"] == "ok"
    assert read["from"] == {"source": "graph.messages", "complete": False,
                            "failed": ["graph.messages.answers"]}
    assert [(m["author"], m["answer"]) for m in read["payload"]["items"]] == [
        ("nora", None), ("person", {"state": "unknown", "step": None, "waits_for": None})]


async def test_more_lines_of_hers_than_one_read_returns_is_unknown_never_an_end(
    world, door, monkeypatch,
):
    monkeypatch.setattr(transcript_history, "_TURN_LINES_MAX", 1)
    await door.send("Fixture question")
    await run(world, Echo(texts=("Fixture first", "Fixture second")))

    read = await door.read()

    assert read["from"] == {"source": "graph.messages", "complete": False,
                            "failed": ["graph.messages.answers"]}
    assert [(m["author"], m["answer"]) for m in read["payload"]["items"]] == [
        ("nora", None), ("nora", None),
        ("person", {"state": "unknown", "step": None, "waits_for": None})]


async def test_a_line_with_no_turn_is_unknown_on_a_whole_page(world, door):
    line = NormalizedMessage(PORTAL, PERSON, "dm", PERSON, None, MS, "Fixture unowed", {},
                             message_id=str(uuid4()), admitted_unit=UNIT)
    await _store(world, PERSON).append(message=line, person_id=PERSON,
                                       delivery_status=DeliveryStatus.SENT)

    read = await door.read()

    assert read["from"]["complete"] is True
    assert [m["answer"] for m in read["payload"]["items"]] == [
        {"state": "unknown", "step": None, "waits_for": None}]
