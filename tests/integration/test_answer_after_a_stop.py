"""A message Nora is stopped on is answered after the start where only her progress mark had left,
and never a second time where more may have, on the real queue, turn, bridge client and ledger."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from nora.engagement.stages import indicate
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.service import DurableActionService
from tests.integration.portal_world import due, process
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


async def _ended(scene: Scene, how: str, there: asyncio.Event) -> None:
    """Run it until `there`; then stop her as a deploy does, or kill her and let her claim lapse."""
    running = asyncio.ensure_future(scene.nora.run_next())
    async with asyncio.timeout(30):
        await there.wait()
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


async def test_a_turn_that_failed_by_itself_is_not_run_again_over_its_mark(scenes):
    scene = await scenes("group", (ANSWER,))

    async def _breaks(**_: Any) -> Any:
        raise RuntimeError("generated")

    scene.model.invoke, answers = _breaks, scene.model.invoke
    await scene.look()
    assert (await scene.row())["state"] == "retryable_failure"
    scene.model.invoke = answers
    await due(scene.world, scene.work)
    await _starts_again(scene)
    assert (await scene.said(), (await scene.row())["state"]) == ([], "uncertain")
