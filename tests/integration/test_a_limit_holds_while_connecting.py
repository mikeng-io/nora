"""A limit on a model call holds in whichever turn of the event loop it ends, also in the one in
which the connection comes up: there the HTTP client cancels a part of its own work, and the two
cancellations may be taken for one."""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.infra.vision import client as vision
from tests.fakes import limits_end_once
from tests.test_vision import RED_PNG, FakeMimo, _client


class _TurnOf:
    """Calls `then` before turn `at` of the running loop. A turn is one look at the sockets, so
    the turns of a connection are the same however slow the machine is."""

    def __init__(self, at: int, then: Any) -> None:
        self._left, self._then = at, then

    def __enter__(self) -> None:
        self._loop: Any = asyncio.get_running_loop()
        self._selector, self._loop._selector = self._loop._selector, self

    def __exit__(self, *_exc: object) -> None:
        self._loop._selector = self._selector

    def select(self, timeout: float | None = None) -> Any:
        self._left -= 1
        if self._left == 0:
            self._then()
            timeout = 0  # there is something to do now
        return self._selector.select(timeout)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._selector, name)


class _AnswersTooLate(FakeMimo):
    """The limit is over once the request is here, at the latest. The answer comes well after
    that, so only a call whose limit was lost ever reads it."""

    def __init__(self, over: asyncio.Event) -> None:
        super().__init__()
        self._over, self.asked_in_time = over, False

    async def completions(self, request: web.Request) -> web.Response:
        self.asked_in_time = not self._over.is_set()
        self._over.set()
        for _ in range(50):
            await asyncio.sleep(0)
        return await super().completions(request)


async def _asked(monkeypatch: Any, turn: int) -> tuple[vision.VisionResult, bool]:
    """One call on a new connection whose limit ends in that turn; was the model asked before?"""
    over = asyncio.Event()
    mimo = _AnswersTooLate(over)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", mimo.completions)
    async with TestServer(app) as server:
        mimo.url = str(server.make_url("/v1"))  # type: ignore[attr-defined]
        with monkeypatch.context() as patched:
            limits_end_once(patched, vision, over)
            with _TurnOf(turn, over.set):
                result = await _client(mimo).describe(data=RED_PNG, media_type="image/png")
    return result, mimo.asked_in_time


async def test_a_limit_holds_in_every_turn_of_a_connection(monkeypatch):
    lost, turn, asked_in_time = [], 0, False
    # From the first turn to the one in which the model has the request, well before 200.
    while not asked_in_time and turn < 200:
        turn += 1
        result, asked_in_time = await _asked(monkeypatch, turn)
        if result.reason != "timeout":
            lost.append((turn, result))
    assert asked_in_time, f"the model was never asked: {result}"
    assert lost == []
    assert turn > 5, "the limit never ended while the connection was being made"
