"""A message Nora is stopped on is answered after the start where only her progress mark had left,
and never a second time where more may have, on the real queue, turn, bridge client and ledger."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.agent.guards import Deliverer
from nora.engagement.pipeline import EngagementPipeline
from nora.engagement.slots import RoomHold
from nora.engagement.stages import indicate
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.service import DurableActionService
from tests.integration.portal_world import due, process
from tests.integration.test_portal_answer_state import HEADS_UP
from tests.integration.test_reply_access import EYES, SECOND, Scene
from tests.integration.test_reply_access import scenes as scenes

pytestmark = pytest.mark.integration

ANSWER = "Fixture answer"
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


@HOW
async def test_a_turn_that_did_something_elsewhere_is_not_run_again(scenes, monkeypatch, how):
    scene = await scenes("group", ({"text": "Fixture relay", "room": SECOND}, ANSWER))
    scene.model.hold.set()
    relay = scene.nora.runner._engagement._tool_registry._relay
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


@pytest.mark.parametrize("fault", ["another has it", "the store is away"])
async def test_what_cannot_be_recorded_first_is_not_sent(scenes, monkeypatch, fault):
    async def _kept(*_: Any, **__: Any) -> bool:
        if fault == "another has it":
            return False
        raise RuntimeError("generated")

    scene = await scenes("group", (ANSWER,))
    monkeypatch.setattr(SqlBridgeStore, "set_owed_again", _kept)
    scene.model.hold.set()
    await scene.look()
    assert await scene.said() == []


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
        assert (await scene.row())["state"] == "retryable_failure"
        assert (scene.bridge.seen, _gave_up(scene)) == ([EYES], 0)  # she is still on it
    await scene.look_again()
    assert (await scene.said(), (await scene.row())["state"]) == ([ANSWER], "done")
    assert scene.bridge.seen[:3] == [EYES, ANSWER, f"-{EYES}"]


async def test_the_tries_of_a_model_that_keeps_failing_are_counted(scenes):
    scene = await scenes("group", (ANSWER,))
    _breaks(scene, 100)
    tries = 0
    while (await scene.row())["state"] in ("pending", "retryable_failure"):
        assert (await scene.row())["attempts"] == tries
        await scene.look_again()
        tries += 1
    assert (tries, (await scene.row())["state"]) == (6, "failed_retained")
    assert (await scene.said(), _gave_up(scene)) == ([], 1)


def _acts(monkeypatch: Any, scene: Scene) -> Any:
    """Something she does for good, by the tool that both rooms have."""
    relay = scene.nora.runner._engagement._tool_registry._relay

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
    assert _gave_up(scene) == (room == "group")  # it is not tried again, so its mark is closed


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


@pytest.mark.parametrize("acted", [False, True])
async def test_a_turn_nobody_heard_runs_again_unless_she_did_something_else(
    scenes, monkeypatch, acted,
):
    """Her hold on the room runs out between its last renewal and the send."""
    before = ({"text": "Fixture relay", "room": SECOND},) if acted else ()
    scene = await scenes("group", (*before, ANSWER))
    _acts(monkeypatch, scene)
    scene.model.hold.set()
    confirm = RoomHold.confirm

    async def then_stalls(self: Any) -> bool:
        confirmed = await confirm(self)
        self._valid_until = 0.0
        return confirmed

    with monkeypatch.context() as stalled:
        stalled.setattr(RoomHold, "confirm", then_stalls)
        await scene.look()
    assert (await scene.said(), scene.bridge.seen) == ([], [EYES])
    await scene.look_again()
    assert (scene.model.invocations, len(scene.relayed)) == ((1, 1) if acted else (2, 0))
