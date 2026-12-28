"""Her hold on the room runs out just before a reply is sent: the person gets the answer once, by
the next run, unless the platform was asked or something that lasts was done. The real queue, turn,
guards, acts and ledger; the hold is lost at a given step and never by the clock."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app import turn_access
from nora.domain.room_hold import CURRENT_HOLD
from nora.engagement.slots import RoomHold
from nora.engagement.stages import indicate
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.act_store import SqlActStore
from nora.platform.bridge.client import BridgeAdapter
from tests.integration.portal_world import reply_acts
from tests.integration.test_answer_after_a_stop import ANSWER, _acts
from tests.integration.test_reply_access import EYES, SECOND, Scene
from tests.integration.test_reply_access import scenes as scenes

pytestmark = pytest.mark.integration

ONCE = [EYES, ANSWER, f"-{EYES}", indicate.DONE]


def _stalls(monkeypatch: Any, times: int = 1) -> None:
    """The process freezes once its hold is confirmed: when it wakes, the lease is over."""
    real = RoomHold.confirm

    async def confirm(self: Any) -> bool:
        nonlocal times
        confirmed = await real(self)
        if times:
            times -= 1
            self._valid_until = 0.0
        return confirmed

    monkeypatch.setattr(RoomHold, "confirm", confirm)


def _loses_it_in(owner: Any, name: str, last: Any = None) -> Any:
    """The renewal notices the lost hold first, and stops the turn while this is written."""
    def lose(monkeypatch: Any) -> None:
        real, lost = getattr(owner, name), []

        async def written(self: Any, *of: Any, **more: Any) -> Any:
            done = await real(self, *of, **more)
            if not lost and (last is None or last(*of, **more)):
                lost.append(name)
                CURRENT_HOLD.get().lose()
                await asyncio.sleep(0)
            return done

        monkeypatch.setattr(owner, name, written)

    return lose


LOST = {
    "after it was confirmed": _stalls,
    "in the note": _loses_it_in(SqlBridgeStore, "set_owed_again"),
    "in the record": _loses_it_in(
        SqlRecordStore, "append", lambda **asked: asked.get("is_nora", False)),
    "in the act": _loses_it_in(
        SqlActStore, "reserve", lambda act: act.identity.executor == "platform.reply"),
}


async def _tag(scene: Scene) -> str:
    return str((await scene.row())["payload"]["tag_id"])


async def _rows_of_hers(scene: Scene) -> list[str]:
    async with scene.world.engine.connect() as conn:
        return list((await conn.execute(sa.select(MESSAGES.c.delivery_status).where(
            MESSAGES.c.is_nora == 1).order_by(MESSAGES.c.id))).scalars())


@pytest.mark.parametrize("lost", LOST)
async def test_a_reply_that_never_left_is_sent_once_by_the_next_run(scenes, monkeypatch, lost):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    LOST[lost](monkeypatch)
    await scene.look()
    assert (scene.bridge.seen, (await scene.row())["state"]) == ([EYES], "pending")
    assert set(await reply_acts(scene.world, await _tag(scene))) <= {"failed"}
    assert await _rows_of_hers(scene) in ([], ["failed"])
    assert "failure" not in await scene.kept_of_the_pass()  # its answer is still to come

    for _ in range(2):
        await scene.look_again()
    assert (scene.bridge.seen, (await scene.row())["state"]) == (ONCE, "done")
    assert scene.model.invocations == 2
    assert await reply_acts(scene.world, await _tag(scene)) == ["done"]
    assert (await _rows_of_hers(scene))[-1] == "sent"


async def test_a_reply_that_never_left_twice_is_still_sent_once(scenes, monkeypatch):
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    _stalls(monkeypatch, 2)
    for _ in range(4):
        await scene.look_again()
    assert (scene.bridge.seen, scene.model.invocations) == (ONCE, 3)


async def _due_in(scene: Scene) -> float:
    async with scene.world.engine.connect() as conn:
        return float((await conn.execute(sa.text(
            "SELECT extract(epoch FROM due_at - updated_at) FROM bridge_work WHERE id = :id"),
            {"id": scene.work})).scalar_one())


@pytest.mark.parametrize(("lost", "asked", "marks"), [
    ("after it was confirmed", 6, [EYES, f"-{EYES}", indicate.GAVE_UP]),
    ("before she is asked", 0, [])])
async def test_a_room_lost_on_every_run_ends_the_turn_after_the_last_try(
    scenes, monkeypatch, lost, asked, marks,
):
    """It waits longer each time, as after a failure of its own. Then its mark says that none comes,
    where one was put."""
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    if lost == "after it was confirmed":
        _stalls(monkeypatch, 100)
    else:
        real = SqlBridgeStore.record_admission

        async def record_admission(self: Any, *of: Any, **more: Any) -> bool:
            CURRENT_HOLD.get().lose()
            return bool(await real(self, *of, **more))

        monkeypatch.setattr(SqlBridgeStore, "record_admission", record_admission)
    waits = []
    for _ in range(12):
        await scene.look_again()
        if (await scene.row())["state"] != "pending":
            break
        waits.append(await _due_in(scene))
    assert waits == [*turn_access._PAUSES, 0.0]
    assert (await scene.row())["state"] == "uncertain"
    assert scene.model.invocations == asked
    assert scene.bridge.seen == marks


@pytest.mark.parametrize("reached", [False, True])
async def test_a_reply_the_bridge_was_asked_for_is_not_sent_again(scenes, monkeypatch, reached):
    """She waits for its answer when the hold is lost; the platform has it, or nobody knows."""
    scene = await scenes("group", (ANSWER,))
    scene.model.hold.set()
    real = BridgeAdapter.send_via_bridge

    async def silent(self: Any, *of: Any, **more: Any) -> Any:
        if reached:
            await real(self, *of, **more)
        CURRENT_HOLD.get().lose()
        await asyncio.Event().wait()

    with monkeypatch.context() as asked:
        asked.setattr(BridgeAdapter, "send_via_bridge", silent)
        await scene.look()
    for _ in range(2):
        await scene.look_again()
    assert await scene.said() == ([ANSWER] if reached else [])
    assert (scene.model.invocations, (await scene.row())["state"]) == (1, "uncertain")


async def test_a_turn_that_did_something_that_lasts_is_not_run_again(scenes, monkeypatch):
    scene = await scenes("group", ({"text": "Fixture relay", "room": SECOND}, ANSWER))
    _acts(monkeypatch, scene)
    scene.model.hold.set()
    _stalls(monkeypatch)
    for _ in range(2):
        await scene.look_again()
    assert (scene.relayed, scene.model.invocations) == (["generated"], 1)
    assert (await scene.said(), (await scene.row())["state"]) == ([], "uncertain")
