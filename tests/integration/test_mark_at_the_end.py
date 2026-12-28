"""What stands on a message once its turn has ended without an answer: the ⚠️ in the place of the
👀, once, also after a stop, and none where it was answered or may not be."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.reply_access import ReplyAccess
from nora.engagement.pipeline import EngagementPipeline
from nora.engagement.slots import RoomHold
from nora.engagement.stages import indicate
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.bridge.service import DurableActionService
from tests.integration.test_answer_after_a_stop import (
    ANSWER,
    GAVE_UP,
    HOW,
    _acts,
    _breaks,
    _delete,
    _ended,
    _gave_up,
    _hang,
    _marked,
    _shown,
    _starts_again,
)
from tests.integration.test_reply_access import EYES, SECOND, Scene
from tests.integration.test_reply_access import scenes as scenes

pytestmark = pytest.mark.integration

CLOSED = [EYES, f"-{EYES}", GAVE_UP]


@pytest.fixture(autouse=True)
def _no_end_by_the_clock(monkeypatch: Any) -> None:
    """A mark that hangs here is one whose process is gone, however slow this machine is."""
    monkeypatch.setattr(indicate, "MARK_SECONDS", 600.0)


def _answered_and_marked(seen: list[str], *end: str) -> None:
    """The 👀 is sent beside the turn: a quick answer may come before it, the end after both."""
    assert (sorted(seen[:2]), seen[2:]) == (sorted([EYES, ANSWER]), list(end))


async def _last_try(scene: Scene) -> None:
    """The turn has one try left, and it fails."""
    async with scene.world.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE bridge_work SET attempts = 5"))
    _breaks(scene, 1)


def _stops_at(monkeypatch: Any, emoji: str, *, remove: bool, after: bool) -> asyncio.Event:
    """The first act with this mark never ends, before or after the platform has it."""
    there, real = asyncio.Event(), BridgeAdapter.react

    async def react(self: Any, **asked: Any) -> Any:
        if (asked["emoji"], asked["remove"]) != (emoji, remove) or there.is_set():
            return await real(self, **asked)
        if after:
            await real(self, **asked)
        there.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(BridgeAdapter, "react", react)
    return there


@HOW
@pytest.mark.parametrize("at", ["before it", "👀 still there", "👀 gone", "⚠️ there", "the end"])
async def test_a_stop_between_the_last_try_and_its_mark_leaves_the_mark(
    scenes, monkeypatch, how, at,
):
    scene = await scenes("group", (ANSWER,))
    await _last_try(scene)
    there = {
        "before it": lambda: _hang(monkeypatch, EngagementPipeline, "end_mark"),
        "👀 still there": lambda: _stops_at(monkeypatch, EYES, remove=True, after=False),
        "👀 gone": lambda: _stops_at(monkeypatch, EYES, remove=True, after=True),
        "⚠️ there": lambda: _stops_at(monkeypatch, GAVE_UP, remove=False, after=True),
        "the end": lambda: _hang(monkeypatch, SqlBridgeStore, "finish_work"),
    }[at]()
    await _ended(scene, how, there)
    # Her model works again by now, and the mark holds: this turn has ended.
    await _starts_again(scene)
    assert (scene.bridge.seen, await scene.said()) == (CLOSED, [])
    assert (await scene.row())["state"] == "uncertain"


async def test_a_mark_whose_outcome_is_unknown_is_put_again_and_stays_one(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    await _last_try(scene)
    there, real = asyncio.Event(), DurableActionService._terminal

    async def _terminal(self: Any, *of: Any, **more: Any) -> Any:
        if scene.bridge.seen[-1] == GAVE_UP and not there.is_set():
            there.set()
            await asyncio.Event().wait()
        return await real(self, *of, **more)

    monkeypatch.setattr(DurableActionService, "_terminal", _terminal)
    await _ended(scene, "killed", there)
    await _starts_again(scene)
    assert (_shown(scene), await scene.said()) == ([GAVE_UP], [])


async def test_an_answered_message_has_its_closing_mark_when_its_turn_ends(scenes, monkeypatch):
    scene, seen = await scenes("group", (ANSWER,)), []
    scene.model.hold.set()
    real = SqlBridgeStore.finish_work

    async def finish_work(self: Any, *of: Any, **more: Any) -> bool:
        seen.extend(scene.bridge.seen)
        return await real(self, *of, **more)

    monkeypatch.setattr(SqlBridgeStore, "finish_work", finish_work)
    await scene.look()
    assert seen == scene.bridge.seen
    _answered_and_marked(seen, f"-{EYES}", indicate.DONE)


@pytest.mark.parametrize("why", ["deleted", "right gone", "access away"])
async def test_who_may_not_be_answered_gets_no_sign_that_nothing_comes(scenes, monkeypatch, why):
    """The turn did something that lasts, so it is not run again, and its message went meanwhile."""
    scene = await scenes("group", ({"text": "Fixture relay", "room": SECOND}, ANSWER))
    scene.model.hold.set()
    there = _hang(monkeypatch, _acts(monkeypatch, scene), "send", after=True)
    await _ended(scene, "stopped", there)
    if why == "deleted":
        await _delete(scene)
    elif why == "right gone":
        await scene.managed.end("grant ended", "group")
    else:
        await scene.managed.outage()
    await _starts_again(scene)
    assert scene.bridge.seen == [EYES, f"-{EYES}"]
    assert (await scene.row())["state"] == "uncertain"


async def test_a_last_fault_outside_the_run_closes_the_mark_too(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    _breaks(scene, 1)
    await scene.look()
    assert scene.bridge.seen == [EYES]
    await _last_try(scene)

    async def run_durable(*_: Any, **__: Any) -> str:
        raise RuntimeError("generated")

    monkeypatch.setattr(EngagementPipeline, "run_durable", run_durable)
    await scene.look_again()
    assert (scene.bridge.seen, (await scene.row())["state"]) == (CLOSED, "failed_retained")


async def test_a_mark_that_cannot_be_closed_does_not_keep_the_turn_open(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    await _last_try(scene)

    async def end_mark(*_: Any, **__: Any) -> None:
        raise RuntimeError("generated")

    monkeypatch.setattr(EngagementPipeline, "end_mark", end_mark)
    await scene.look()
    assert (await scene.row())["state"] == "failed_retained"


async def test_a_turn_that_another_process_has_puts_no_mark(scenes):
    scene = await scenes("group", (ANSWER,))
    await _last_try(scene)
    real = scene.model.invoke

    async def taken_over(**kwargs: Any) -> Any:
        await _marked(scene)  # sent beside the turn, and refused once the turn is lost
        async with scene.world.engine.begin() as conn:
            await conn.execute(sa.text("UPDATE bridge_work SET generation = generation + 1"))
        return await real(**kwargs)

    scene.model.invoke = taken_over
    await scene.look()
    assert (scene.bridge.seen, _gave_up(scene)) == ([EYES], 0)  # it does not even try


async def _is_a_command(scene: Scene, parse: Any) -> None:
    async with scene.world.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE bridge_work SET payload = jsonb_set("
                                   "payload, '{occasion}', '\"room_command\"')"))
    scene.nora.runner._engagement._room_commands = SimpleNamespace(parse=parse)


async def test_a_room_command_that_fails_shows_it(scenes):
    scene = await scenes("group", (ANSWER,))

    def parse(_: Any) -> Any:
        raise RuntimeError("generated")

    await _is_a_command(scene, parse)
    await scene.look()
    await scene.look_again()
    assert (scene.bridge.seen, (await scene.row())["state"]) == (CLOSED, "uncertain")


@pytest.mark.parametrize("what", ["turn", "command"])
async def test_where_an_answer_may_have_arrived_nothing_says_that_none_comes(
    scenes, monkeypatch, what,
):
    """The platform has it, and its bridge could not record that."""
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    if what == "command":
        await _is_a_command(scene, lambda _: ANSWER)
    real = DurableActionService._terminal

    async def _terminal(self: Any, action_id: str, *of: Any, **more: Any) -> Any:
        return None if ":send:" in action_id else await real(self, action_id, *of, **more)

    monkeypatch.setattr(DurableActionService, "_terminal", _terminal)
    await scene.look()
    await scene.look_again()
    _answered_and_marked(scene.bridge.seen, f"-{EYES}")


@pytest.mark.parametrize("emoji", [EYES, GAVE_UP])
async def test_a_mark_that_never_comes_back_keeps_no_turn_open(scenes, monkeypatch, emoji):
    """The time for the marks is over once the platform hangs, and not before."""
    scene = await scenes("group", (ANSWER,))
    await _last_try(scene)
    hangs, limits = _stops_at(monkeypatch, emoji, remove=False, after=False), []

    def timeout(_: float) -> asyncio.Timeout:
        limits.append(asyncio.timeout(0 if hangs.is_set() else None))
        return limits[-1]

    async def time_is_over() -> None:
        await hangs.wait()
        for limit in limits:
            with contextlib.suppress(RuntimeError):  # one that has ended already
                limit.reschedule(asyncio.get_running_loop().time())

    monkeypatch.setattr(indicate, "asyncio", SimpleNamespace(**vars(asyncio) | {
        "timeout": timeout}))
    over = asyncio.create_task(time_is_over())
    async with asyncio.timeout(60):
        await scene.nora.run_next()
        await over
    assert (await scene.row())["state"] == "failed_retained"
    assert scene.bridge.seen == ([] if emoji == EYES else [EYES, f"-{EYES}"])


async def test_a_send_that_is_recorded_while_access_is_asked_leaves_no_warning(
    scenes, monkeypatch,
):
    scene = await scenes("group", (ANSWER,))
    await _last_try(scene)
    ask, store, asked = ReplyAccess.ask, scene.world.bridge, []

    async def ask_meanwhile(self: Any) -> bool | None:
        asked.append("generated")
        async with scene.world.engine.begin() as conn:
            assert (await store.reserve_action(
                conn, action_id=f"w-{scene.work}:send:1", platform="signal",
                account_key="generated", owner_kind="work", owner_id=f"w-{scene.work}",
                owner_generation=1, op="send", request={"text": ANSWER}))[0] == "execute"
        return await ask(self)

    monkeypatch.setattr(ReplyAccess, "ask", ask_meanwhile)
    await scene.look()
    assert (len(asked), scene.bridge.seen) == (1, [EYES, f"-{EYES}"])


async def test_a_reply_refused_for_a_lost_hold_shows_that_nothing_comes(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    confirm = RoomHold.confirm

    async def then_stalls(self: Any) -> bool:
        confirmed = await confirm(self)
        self._valid_until = 0.0
        return confirmed

    with monkeypatch.context() as stalled:
        stalled.setattr(RoomHold, "confirm", then_stalls)
        await scene.look()
    assert scene.bridge.seen == [EYES]
    await scene.look_again()
    assert (scene.bridge.seen, (await scene.row())["state"]) == (CLOSED, "uncertain")
