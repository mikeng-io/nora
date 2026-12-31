"""What a delivery says where it stopped before anybody was asked to send it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from nora.domain.ports import OutboundQuote, SendResult
from nora.domain.room_hold import CURRENT_HOLD
from tests.infra.test_room_holds import _Polls
from tests.test_guards_deliverer import _deliverer
from tests.test_guards_deliverer import doctrine as doctrine
from tests.test_guards_deliverer import store as store
from tests.unit.test_reaction_send import ROW


class _Hold:
    """A hold that is confirmed and has run out by the time of the send, or not."""

    def __init__(self, alive: bool) -> None:
        self.lost = self.spoke = False
        self.still = None
        self._alive = alive

    async def confirm(self) -> bool:
        return True

    def alive(self) -> bool:
        return self._alive


class _Acts:
    def __init__(self, hangs: bool = False) -> None:
        self.told: list[SendResult] = []
        self.hangs, self.there = hangs, asyncio.Event()

    async def run(self, _name: str, _target: Any, _event: str, _ordinal: int, invoke: Any,
                  **_: Any) -> SendResult:
        if self.hangs:
            self.there.set()
            await asyncio.Event().wait()
        self.told.append(await invoke())
        return self.told[-1]


async def _reacts(deliverer: Any) -> Any:
    return await deliverer.react(emoji="\N{THUMBS UP SIGN}", row=ROW, quote=OutboundQuote(1, "a"))


async def _sends(deliverer: Any) -> Any:
    return await deliverer.deliver("Fixture answer")


async def _asks(deliverer: Any) -> Any:
    return await deliverer.poll(question="Fixture?", options=("a", "b"), multiple=False)


async def _votes(deliverer: Any) -> Any:
    return await deliverer.vote(poll="1", options=("0",))


SAYS = pytest.mark.parametrize("says", [_sends, _asks])


def _bound(store: Any, doctrine: Any, acts: _Acts, *, alive: bool) -> tuple[Any, _Polls]:
    sink = _Polls()
    bound = CURRENT_HOLD.set(_Hold(alive))  # type: ignore[arg-type]
    try:
        deliverer = _deliverer(store, doctrine, sink)
    finally:
        CURRENT_HOLD.reset(bound)
    deliverer._delivery_acts = acts
    return deliverer, sink


@pytest.mark.parametrize("alive", [True, False])
@pytest.mark.parametrize("says", [_sends, _asks, _reacts, _votes])
async def test_a_lapsed_hold_is_told_apart_from_a_failed_send(store, doctrine, says, alive):
    acts = _Acts()
    deliverer, sink = _bound(store, doctrine, acts, alive=alive)
    sink.react = AsyncMock(return_value=SendResult(ok=True))  # type: ignore[attr-defined]
    await says(deliverer)
    assert [told.never_left for told in acts.told] == [not alive]
    assert (deliverer._hold.spoke, deliverer._hold.lost) == (alive, not alive)


@SAYS
async def test_a_message_stopped_before_it_was_asked_for_leaves_no_row_open(store, doctrine, says):
    acts = _Acts(hangs=True)
    deliverer, _ = _bound(store, doctrine, acts, alive=True)
    running = asyncio.ensure_future(says(deliverer))
    await acts.there.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    [row] = await store.recent(conversation_id="g1", limit=5)
    assert row.delivery_status.value == "failed"


@SAYS
async def test_a_stop_stays_a_stop_where_its_row_cannot_be_closed(store, doctrine, says, caplog):
    acts = _Acts(hangs=True)
    deliverer, _ = _bound(store, doctrine, acts, alive=True)
    closing = AsyncMock(side_effect=OSError("the store is away"))
    deliverer._store = SimpleNamespace(
        append=store.append, set_delivery_outcome=closing, recent=store.recent)
    running = asyncio.ensure_future(says(deliverer))
    await acts.there.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    closing.assert_awaited_once()
    assert "a message that never left stays open" in caplog.text


@SAYS
async def test_one_stopped_while_the_platform_is_asked_stays_open(store, doctrine, says):
    acts, asked = _Acts(), asyncio.Event()
    deliverer, sink = _bound(store, doctrine, acts, alive=True)

    async def hangs(**_: Any) -> Any:
        asked.set()
        await asyncio.Event().wait()

    sink.send = sink.poll = hangs  # type: ignore[method-assign]
    running = asyncio.ensure_future(says(deliverer))
    await asked.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    [row] = await store.recent(conversation_id="g1", limit=5)
    assert row.delivery_status.value == "pending"


@SAYS
async def test_a_row_written_while_the_turn_is_stopped_is_closed(store, doctrine, says):
    deliverer, _ = _bound(store, doctrine, _Acts(), alive=True)
    there, append = asyncio.Event(), store.append

    async def slow(**asked: Any) -> int:
        row = await append(**asked)
        there.set()
        await asyncio.sleep(0)
        return row

    deliverer._store = SimpleNamespace(
        append=slow, set_delivery_outcome=store.set_delivery_outcome, recent=store.recent)
    running = asyncio.ensure_future(says(deliverer))
    await there.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    [row] = await store.recent(conversation_id="g1", limit=5)
    assert row.delivery_status.value == "failed"
