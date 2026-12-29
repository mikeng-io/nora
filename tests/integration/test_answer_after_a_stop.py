"""A message Nora is stopped on is answered after the start where only her progress mark had left,
and never a second time where more may have, on the real queue, turn, bridge client and ledger."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.agent.guards import Deliverer
from nora.engagement import pipeline
from nora.engagement.pipeline import EngagementPipeline
from nora.engagement.stages import indicate
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.inspection import QueueInspector
from nora.platform.bridge.rehydrate import message_from_dict
from nora.platform.bridge.service import DurableActionService
from tests.integration.portal_world import GROUP, due, owe_on_signal, process, turn_row
from tests.integration.test_portal_answer_state import HEADS_UP
from tests.integration.test_reply_access import EYES, MS, SECOND, Scene
from tests.integration.test_reply_access import scenes as scenes

pytestmark = pytest.mark.integration

ANSWER, SECOND_ANSWER = "Fixture answer", "Fixture second answer"
GAVE_UP = indicate.GAVE_UP


def _hang(monkeypatch: Any, owner: Any, name: str, *, after: bool = False) -> asyncio.Event:
    """The first call of `owner.name` never ends; the event says that it is there."""
    real, there = getattr(owner, name), asyncio.Event()

    async def hanging(*of: Any, **more: Any) -> Any:
        if there.is_set():
            return await real(*of, **more)
        if after:
            await real(*of, **more)
        there.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(owner, name, hanging)
    return there


def _shown(scene: Scene) -> list[str]:
    """Her marks that stand on the message: one put twice is one."""
    shown: dict[str, None] = {}
    for seen in scene.bridge.seen:
        if seen.startswith("-"):
            shown.pop(seen[1:], None)
        elif not seen.startswith("Fixture"):
            shown[seen] = None
    return list(shown)


async def _marked(scene: Scene) -> None:
    while EYES not in scene.bridge.seen:  # noqa: ASYNC110 — the platform tells nobody
        await asyncio.sleep(0.01)


async def _ended(
    scene: Scene, how: str, there: asyncio.Event, *, marked: bool = True,
) -> None:
    """Run it until `there`; then stop her as a deploy does, or kill her and let her claim lapse."""
    running = asyncio.ensure_future(scene.nora.run_next())
    async with asyncio.timeout(30):
        await there.wait()
        if marked:
            await _marked(scene)
        if how == "killed":
            await due(scene.world, scene.work, lease=True)
            async with scene.world.engine.begin() as conn:
                await conn.execute(sa.text("DELETE FROM room_hold"))
            return
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await scene.nora.background.cancel_all()


async def _starts_again(scene: Scene) -> None:
    """Another process of her takes what is due."""
    scene.model.hold.set()
    adapters = scene.nora.runner._adapters
    before, scene.nora = scene.nora, process(
        scene.world, scene.model, access=scene.managed.services.access,
        platform=adapters["signal"])
    scene.nora.runner._live_platforms = before.runner._live_platforms
    try:
        await scene.look()
    finally:
        await scene.nora.close()
        scene.nora = before


HOW = pytest.mark.parametrize("how", ["stopped", "killed"])


@HOW
@pytest.mark.parametrize("where", ["after the mark", "while the model answers"])
async def test_a_message_with_her_mark_alone_is_answered_after_the_start(
    scenes, monkeypatch, how, where,
):
    scene = await scenes("group", (ANSWER,))
    there = scene.model.entered if where != "after the mark" else _hang(
        monkeypatch, scene.nora.runner._engagement._context, "assemble")
    await _ended(scene, how, there)
    assert await scene.said() == []

    await _starts_again(scene)
    assert await scene.said() == [ANSWER]
    row = await scene.row()
    assert (row["state"], row["result"]["disposition"]) == ("done", "message_send")
    # One mark all the time, and no sign in between that she had given up.
    assert scene.bridge.seen[:3] == [EYES, ANSWER, f"-{EYES}"]
    assert GAVE_UP not in scene.bridge.seen and scene.bridge.seen.count(EYES) == 1
    assert "failure" not in await scene.kept_of_the_pass()


def _in_the_outbox(monkeypatch: Any, _scene: Scene) -> asyncio.Event:
    """Its row stands as pending, and no bridge was asked."""
    return _hang(monkeypatch, BridgeAdapter, "send_via_bridge")


def _taken_by_the_platform(monkeypatch: Any, scene: Scene) -> asyncio.Event:
    """The platform has it, and the bridge had not recorded that."""
    there, real = asyncio.Event(), DurableActionService._terminal

    async def _terminal(self: Any, action_id: str, *of: Any, **more: Any) -> Any:
        if ":send:" in action_id and not there.is_set():
            there.set()
            await asyncio.Event().wait()
        return await real(self, action_id, *of, **more)

    monkeypatch.setattr(DurableActionService, "_terminal", _terminal)
    return there


def _told_by_the_bridge(monkeypatch: Any, scene: Scene) -> asyncio.Event:
    """It was sent and the bridge said so, and Nora had not recorded that."""
    return _hang(monkeypatch, type(scene.nora.store), "set_delivery_outcome")


@HOW
@pytest.mark.parametrize(("stop_at", "said"), [
    (_in_the_outbox, []), (_taken_by_the_platform, [ANSWER]), (_told_by_the_bridge, [ANSWER])])
async def test_an_answer_that_may_have_gone_out_is_never_sent_again(
    scenes, monkeypatch, how, stop_at, said,
):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    await _ended(scene, how, stop_at(monkeypatch, scene))
    assert await scene.said() == said

    for _ in range(2):
        await _starts_again(scene)
        await due(scene.world, scene.work)
    assert await scene.said() == said
    assert (scene.model.invocations, (await scene.row())["state"]) == (1, "uncertain")
    # Where it may have been heard, no sign says that nothing comes.
    assert _shown(scene) == ([] if said else [GAVE_UP])


async def test_the_ledger_is_believed_before_the_turns_own_word(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    await _ended(scene, "killed", _taken_by_the_platform(monkeypatch, scene))
    async with scene.world.engine.begin() as conn:
        said = sa.bindparam("said", {"owed_again": True}, pg.JSONB)
        await conn.execute(sa.text(
            "UPDATE bridge_work SET result = result || :said").bindparams(said))
    await _starts_again(scene)
    assert (await scene.said(), (await scene.row())["state"]) == ([ANSWER], "uncertain")


async def test_a_stop_while_the_note_is_written_is_kept_as_the_end_of_the_turn(scenes, monkeypatch):
    """Its write may have landed, and then no later run says how the turn ended."""
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    await _ended(scene, "stopped", _hang(monkeypatch, SqlBridgeStore, "set_owed_again", after=True))
    assert "failure" in await scene.kept_of_the_pass()
    await _starts_again(scene)
    assert (await scene.said(), (await scene.row())["state"]) == ([], "uncertain")


@HOW
async def test_a_turn_that_did_something_elsewhere_is_not_run_again(scenes, monkeypatch, how):
    scene = await scenes("group", ({"text": "Fixture relay", "room": SECOND}, ANSWER))
    scene.model.hold.set()
    relay = scene.nora.runner._engagement._tool_registry._deps.conversation.relay
    await _ended(scene, how, _hang(monkeypatch, relay, "_speak", after=True))
    assert len(scene.relayed) == 1

    await _starts_again(scene)
    assert (len(scene.relayed), await scene.said()) == (1, [])
    assert (await scene.row())["state"] == "uncertain"


async def test_who_may_not_be_answered_any_more_after_the_start_gets_no_answer(scenes):
    scene = await scenes("group", (ANSWER,))
    await _ended(scene, "stopped", scene.model.entered)
    await scene.managed.end("grant ended", "group")
    await _starts_again(scene)
    assert (await scene.said(), scene.bridge.seen) == ([], [EYES, f"-{EYES}"])
    assert (await scene.row())["state"] == "intentional_skip"


async def test_what_cannot_be_recorded_first_is_not_done_and_is_tried_again(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()

    async def set_owed_again(*_: Any, **__: Any) -> bool:
        raise RuntimeError("generated")

    with monkeypatch.context() as away:
        away.setattr(SqlBridgeStore, "set_owed_again", set_owed_again)
        await scene.look()
    row = await scene.row()
    assert (row["state"], row["result"]["disposition"]) == ("retryable_failure", "handler_error")
    assert (scene.bridge.seen, _gave_up(scene)) == ([EYES], 0)
    await scene.look_again()
    assert (await scene.said(), (await scene.row())["state"]) == ([ANSWER], "done")


async def test_a_run_whose_turn_another_process_has_does_nothing_that_lasts(scenes, monkeypatch):
    scene = await scenes("group", ({"text": "Fixture relay", "room": SECOND}, ANSWER))
    _acts(monkeypatch, scene)

    async def taken_over() -> None:
        async with scene.world.engine.begin() as conn:
            await conn.execute(sa.text("UPDATE bridge_work SET generation = generation + 1"))

    await scene.while_she_works(taken_over)
    row = await scene.row()
    assert (scene.relayed, await scene.said()) == ([], [])
    assert (row["state"], row["result"]["owed_again"]) == ("running", True)  # the other's to end


async def test_a_room_command_that_may_have_acted_is_not_carried_out_again(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    async with scene.world.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE bridge_work SET payload = jsonb_set("
                                   "payload, '{occasion}', '\"room_command\"')"))
    done = []

    async def command(self: Any, *_: Any, **__: Any) -> None:
        done.append("generated")

    monkeypatch.setattr(EngagementPipeline, "_run_room_command", command)
    await _ended(scene, "stopped", _hang(
        monkeypatch, EngagementPipeline, "_run_room_command", after=True))
    await _starts_again(scene)
    assert (done, (await scene.row())["state"]) == (["generated"], "uncertain")


@pytest.mark.parametrize("how", ["interrupted", "failed"])
async def test_only_a_run_that_failed_is_marked_as_failed_in_the_trace(scenes, monkeypatch, how):
    scene, told = await scenes("group", (ANSWER,)), []
    monkeypatch.setattr(pipeline, "failed", told.append)
    if how == "interrupted":
        await _ended(scene, "stopped", scene.model.entered)
    else:
        _breaks(scene, 1)
        await scene.look()
    assert told == ([] if how == "interrupted" else ["llm_error"])


def _gave_up(scene: Scene) -> int:
    """How often she meant to close a mark with the sign that nothing comes."""
    return int(scene.nora.metrics.get("nora_reactions_total", phase="gave_up"))


def _breaks(scene: Scene, times: int) -> None:
    """Her model fails so many times, and then answers."""
    answers = scene.model.invoke

    async def invoke(**kwargs: Any) -> Any:
        nonlocal times
        times -= 1
        if times < 0:
            return await answers(**kwargs)
        raise RuntimeError("generated")

    scene.model.invoke = invoke
    scene.model.hold.set()


async def test_a_turn_whose_model_failed_is_answered_by_the_next_try(scenes):
    scene = await scenes("group", (ANSWER,))
    _breaks(scene, 2)
    for _ in range(2):
        await scene.look_again()
        assert await scene.nora.run_next() is None  # not before its pause is over
        assert (await scene.row())["state"] == "retryable_failure"
        assert (scene.bridge.seen, _gave_up(scene)) == ([EYES], 0)  # she is still on it
    await scene.look_again()
    assert (await scene.said(), (await scene.row())["state"]) == ([ANSWER], "done")
    assert scene.bridge.seen[:3] == [EYES, ANSWER, f"-{EYES}"]


async def test_a_model_that_keeps_failing_is_tried_again_after_longer_and_longer_pauses(scenes):
    scene = await scenes("group", (ANSWER,))
    _breaks(scene, 100)
    pauses = []
    while True:
        await scene.look_again()
        row = await scene.row()
        if row["state"] != "retryable_failure":
            break
        async with scene.world.engine.connect() as conn:
            left = await conn.scalar(sa.text("SELECT extract(epoch FROM due_at - updated_at)"
                                             " FROM bridge_work"))
        pauses.append(round(left))
    assert (pauses, row["state"]) == ([5, 15, 30, 60, 120], "failed_retained")
    assert await scene.said() == []
    assert scene.bridge.seen == [EYES, f"-{EYES}", GAVE_UP]


async def test_a_fault_before_the_turn_began_has_the_same_pause(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()

    async def owner_actions(*_: Any) -> Any:
        raise RuntimeError("generated")

    with monkeypatch.context() as broken:
        broken.setattr(SqlBridgeStore, "owner_actions", owner_actions)
        await scene.look()
    assert (await scene.row())["state"] == "retryable_failure"
    assert await scene.nora.run_next() is None
    await scene.look_again()
    assert await scene.said() == [ANSWER]


async def test_while_a_failed_turn_waits_the_rooms_next_message_is_answered_and_neither_is_lost(
    scenes,
):
    scene = await scenes("group", (ANSWER,), (SECOND_ANSWER,))
    _breaks(scene, 1)
    await scene.look()
    # Past the seconds in which a second tag of a room counts as the same one.
    scene.nora.runner._engagement._debounce._clock = lambda: time.time() + 60
    later = await owe_on_signal(scene.world, "Fixture second question", at_ms=MS + 60_000)
    store = scene.world.bridge
    # Nothing is overdue, and the room is looked at again for the later one at once.
    assert (await store.next_due("signal", GROUP)) == (await turn_row(scene.world, later))["due_at"]
    await scene.look()
    assert await scene.said() == [ANSWER]
    assert (await turn_row(scene.world, later))["state"] == "done"
    first = await scene.row()
    assert first["state"] == "retryable_failure"
    assert await store.next_due("signal", GROUP) == first["due_at"]
    waiting = await QueueInspector(None, engine=scene.world.engine).inspect([], platform="signal")
    assert (waiting.deferred, waiting.oldest_due_seconds) == ({"retryable_failure": 1}, 0.0)

    await scene.look_again()
    assert await scene.said() == [ANSWER, SECOND_ANSWER]
    assert (await scene.row())["state"] == "done"


@pytest.mark.parametrize("room", ["group", "direct"])
async def test_a_turn_that_hung_until_its_deadline_is_not_run_again(scenes, room):
    scene = await scenes(room, (ANSWER,))
    scene.nora.runner._engagement._timeout_seconds = 0.2
    for _ in range(2):
        await scene.look_again()
    row = await scene.row()
    assert (row["state"], row["result"]["disposition"]) == ("failed_retained", "timed_out")
    assert (scene.model.invocations, await scene.said()) == (0, [])
    assert scene.bridge.seen == ([EYES, f"-{EYES}", GAVE_UP] if room == "group" else [])


def _acts(monkeypatch: Any, scene: Scene) -> Any:
    """Something she does for good, by the tool that both rooms have."""
    relay = scene.nora.runner._engagement._tool_registry._deps.conversation.relay

    async def send(**_: Any) -> dict[str, str]:
        scene.relayed.append("generated")
        return {"status": "sent"}

    monkeypatch.setattr(relay, "send", send)
    return relay


@pytest.mark.parametrize("room", ["group", "direct"])
async def test_a_turn_that_failed_after_it_acted_is_not_run_again(scenes, monkeypatch, room):
    scene = await scenes(room, ({"text": "Fixture relay", "room": SECOND},))
    _acts(monkeypatch, scene)
    answers = scene.model.invoke

    async def fails_at_last(**kwargs: Any) -> Any:
        await answers(**kwargs)
        raise RuntimeError("generated")

    scene.model.invoke = fails_at_last
    scene.model.hold.set()
    for _ in range(2):
        await scene.look_again()
    assert (len(scene.relayed), (await scene.row())["state"]) == (1, "uncertain")
    assert scene.bridge.seen == ([EYES, f"-{EYES}", GAVE_UP] if room == "group" else [])


@HOW
@pytest.mark.parametrize("room", ["group", "direct"])
async def test_where_she_puts_no_mark_what_she_did_is_not_done_twice_either(
    scenes, monkeypatch, how, room,
):
    scene = await scenes(room, ({"text": "Fixture relay", "room": SECOND}, ANSWER))
    scene.model.hold.set()
    monkeypatch.setattr(EngagementPipeline, "_begin_indicator", lambda *_, **__: None)
    there = _hang(monkeypatch, _acts(monkeypatch, scene), "send", after=True)
    await _ended(scene, how, there, marked=False)

    await _starts_again(scene)
    assert (len(scene.relayed), await scene.said()) == (1, [])
    assert (await scene.row())["state"] == "uncertain"


@HOW
async def test_a_private_chat_goes_on_after_a_first_line(scenes, monkeypatch, how):
    scene = await scenes("direct", (HEADS_UP, ANSWER), (ANSWER,))
    scene.model.hold.set()
    there, real = asyncio.Event(), Deliverer.deliver

    async def deliver(self: Any, text: str, **more: Any) -> bool:
        if text == ANSWER and not there.is_set():
            there.set()
            await asyncio.Event().wait()
        return await real(self, text, **more)

    monkeypatch.setattr(Deliverer, "deliver", deliver)
    await _ended(scene, how, there, marked=False)
    assert await scene.said() == [HEADS_UP["text"]]
    await _starts_again(scene)
    assert await scene.said() == [HEADS_UP["text"], ANSWER]
    assert (await scene.row())["state"] == "done"


@pytest.mark.parametrize("room", ["group", "direct"])
async def test_a_model_that_fails_late_is_not_run_again(scenes, room):
    scene = await scenes(room, (ANSWER,))
    scene.nora.runner._engagement._timeout_seconds = 1.0
    tries = []

    async def late(**_: Any) -> Any:
        tries.append("generated")
        await asyncio.sleep(0.6)
        raise RuntimeError("generated")

    scene.model.invoke = late
    for _ in range(2):
        await scene.look_again()
    row = await scene.row()
    assert (row["state"], row["result"]["disposition"]) == ("failed_retained", "timed_out")
    assert len(tries) == 1


async def _delete(scene: Scene) -> None:
    row = (await scene.row())["payload"]["message_row_id"]
    assert await scene.nora.store.hide_message(message_id=row, now_ms=MS)


async def _failed_once(scene: Scene) -> None:
    _breaks(scene, 1)
    await scene.look()


async def _stopped_once(scene: Scene) -> None:
    await _ended(scene, "stopped", scene.model.entered)
    scene.model.hold.set()


async def _found_the_room_busy(scene: Scene) -> None:
    scene.model.hold.set()
    slots, key = scene.nora.runner._slots, ("signal", GROUP)
    assert await slots.try_acquire(key) is not None
    await scene.look()
    assert (await scene.row())["result"]["waiting_for"] == "speaking_slot_busy"
    await slots.release_and_dispatch(key)


@pytest.mark.parametrize(("waits", "marks"), [
    (_failed_once, [EYES, f"-{EYES}"]), (_stopped_once, [EYES, f"-{EYES}"]),
    (_found_the_room_busy, [])])
async def test_a_message_deleted_while_its_turn_waits_is_not_answered(scenes, waits, marks):
    scene = await scenes("group", (ANSWER,))
    await waits(scene)
    before = scene.model.invocations
    await _delete(scene)
    await scene.look_again()
    row = await scene.row()
    assert (row["state"], row["result"]["admission"]) == ("intentional_skip", "message_deleted")
    assert (scene.model.invocations, await scene.said(), scene.bridge.seen) == (before, [], marks)


async def test_an_edited_message_whose_turn_waits_is_still_answered(scenes):
    scene = await scenes("group", (ANSWER,))
    await _failed_once(scene)
    payload = (await scene.row())["payload"]
    await scene.nora.store.append_edit(message_id=payload["message_row_id"], message=replace(
        message_from_dict(payload["message"]), body="Fixture edited", timestamp=MS + 1))
    await scene.look_again()
    assert await scene.said() == [ANSWER]
