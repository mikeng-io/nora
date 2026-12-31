"""The public door's closing runs every close whatever fails, and its health paths can carry no
route of the door's own."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from nora.app import public_door_process
from nora.app.public_door import PublicDoorError, close_each
from nora.app.public_door_process import (
    LIVE_PATH,
    READY_PATH,
    PublicDoorProcess,
    Readiness,
    with_health,
)
from nora.obs.health import serve


async def test_a_close_that_fails_does_not_skip_the_others_and_raises_fixed_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    closed: list[str] = []

    async def first() -> None:
        closed.append("first")

    async def failing() -> None:
        closed.append("failing")
        raise OSError("generated close failure at postgresql://door:generated-secret@db")

    async def last() -> None:
        closed.append("last")

    with pytest.raises(PublicDoorError) as raised:
        await close_each((first, failing, last))

    assert closed == ["first", "failing", "last"]
    # Its own message may name a host or a key: only its class is said, and fixed words raised.
    assert str(raised.value) == "a part of the public door did not close"
    assert raised.value.__cause__ is None and raised.value.__context__ is None
    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert logged == ["public door: a close failed (OSError)"]


@pytest.mark.parametrize("path", [LIVE_PATH, READY_PATH])
def test_a_route_on_a_health_path_is_refused(path: str) -> None:
    async def _handler(_request: web.Request) -> web.Response:
        return web.Response()

    app = web.Application()
    app.router.add_get(path, _handler)

    async def _never() -> None:
        return None

    with pytest.raises(ValueError, match="health path"):
        with_health(app, Readiness({}, boot=_never, timeout=1.0))


class _Probing:
    """A readiness loop that, once cancelled, closes its connection when `answers` is set."""

    def __init__(self) -> None:
        self.closing, self.answers, self.ended = asyncio.Event(), asyncio.Event(), ""

    async def run(self, _interval: float) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            self.closing.set()
            self.ended = "interrupted"
            await self.answers.wait()
            self.ended = "closed"


async def _stopped_run(
    monkeypatch: pytest.MonkeyPatch, probing: _Probing,
) -> PublicDoorProcess:
    """A process whose run was cancelled and has ended while `probing` is still closing."""
    async def _started(_self: Any) -> None:
        return None

    monkeypatch.setattr(public_door_process, "door_settings", lambda _cfg: (None, ""))
    async def _no_providers() -> None:
        return None

    monkeypatch.setattr(PublicDoorProcess, "start", _started)
    monkeypatch.setattr(PublicDoorProcess, "parts", SimpleNamespace(
        providers=SimpleNamespace(run=_no_providers)))
    process = PublicDoorProcess(None)  # type: ignore[arg-type]
    process.reload, process.readiness = object(), probing  # type: ignore[assignment]
    running = asyncio.ensure_future(process.run())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
    assert probing.closing.is_set() and probing.ended == "interrupted"
    return process


async def test_stopping_lets_a_loop_finish_closing_its_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run ends with the first loop that ends; the other is not cancelled again."""
    probing = _Probing()
    process = await _stopped_run(monkeypatch, probing)
    stopping = asyncio.ensure_future(process.shutdown())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    probing.answers.set()
    await stopping

    assert probing.ended == "closed"


async def test_stopping_ends_though_a_connection_never_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probing = _Probing()
    process = await _stopped_run(monkeypatch, probing)
    monkeypatch.setattr(public_door_process, "LOOP_CLOSE_SECONDS", 0.01)

    async with asyncio.timeout(5):
        await process.shutdown()

    assert probing.ended == "interrupted"


async def test_a_start_that_fails_cleans_its_runner_up_though_undoing_the_start_fails() -> None:
    cleaned: list[str] = []
    app = web.Application()

    async def _starting(_app: web.Application) -> None:
        raise RuntimeError("generated start failure")

    async def _undoing(_app: web.Application) -> None:
        raise OSError("generated shutdown failure")

    async def _held(_app: web.Application) -> AsyncIterator[None]:
        yield  # opened before the start fails, as the change listener is
        cleaned.append("cleaned")

    app.cleanup_ctx.append(_held)
    app.on_startup.append(_starting)
    app.on_shutdown.append(_undoing)
    with pytest.raises(OSError, match="generated shutdown failure"):
        await serve(app, 0, host="127.0.0.1")
    assert cleaned == ["cleaned"]


def _asking(probing: _Probing) -> Readiness:
    """A check of two questions: one stops at once, the other closes as `probing` does."""
    async def _closing() -> bool:
        await probing.run(0)
        return True

    async def _at_once() -> bool:
        await asyncio.Event().wait()
        return True

    async def _never() -> None:
        return None

    return Readiness({"quick": _at_once, "database": _closing}, boot=_never, timeout=60.0)


async def test_a_cancelled_check_ends_after_every_question_has_closed() -> None:
    probing = _Probing()
    checking = asyncio.ensure_future(_asking(probing).check())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    checking.cancel()
    await probing.closing.wait()
    for _ in range(5):
        await asyncio.sleep(0)
    assert not checking.done()

    probing.answers.set()
    with pytest.raises(asyncio.CancelledError):
        await checking
    assert probing.ended == "closed"


async def test_a_cancelled_check_ends_though_a_question_never_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The door may be stopped while it opens, where only the check itself bounds the wait."""
    probing = _Probing()
    monkeypatch.setattr(public_door_process, "LOOP_CLOSE_SECONDS", 0.01)
    checking = asyncio.ensure_future(_asking(probing).check())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    checking.cancel()
    try:
        done, _ = await asyncio.wait({checking}, timeout=5)
        assert done and checking.cancelled()
        assert probing.ended == "interrupted"
    finally:
        probing.answers.set()


class _Dependency:
    """What one question asks. A round begun while `held` is set ends only when it is released."""

    def __init__(self) -> None:
        self.answers, self.asked = False, 0
        self.begun, self.held = asyncio.Event(), asyncio.Event()
        self.held.set()

    async def __call__(self) -> bool:
        self.asked += 1
        answer = self.answers
        self.begun.set()
        await self.held.wait()
        return answer


class _Counting(Readiness):
    """Says when as many requests wait for an answer as are expected."""

    def __init__(self, dependency: _Dependency, boot: Any) -> None:
        super().__init__({"kratos": dependency}, boot=boot, timeout=60.0)
        self.waiting, self.expected, self.all_wait = 0, 0, asyncio.Event()

    async def recheck(self) -> bool:
        self.waiting += 1
        if self.waiting == self.expected:
            self.all_wait.set()
        return await super().recheck()


def _door_on(dependency: _Dependency) -> tuple[_Counting, TestClient[Any, Any]]:
    async def _boot() -> None:
        return None

    async def _handler(_request: web.Request) -> web.Response:
        return web.Response(text="served")

    app = web.Application()
    app.router.add_get("/", _handler)
    readiness = _Counting(dependency, _boot)
    return readiness, TestClient(TestServer(with_health(app, readiness)))


async def test_a_request_asks_again_when_the_round_before_it_was_frozen() -> None:
    """On Lambda the loop stands still between requests: no interval passes here."""
    dependency = _Dependency()
    readiness, client = _door_on(dependency)
    async with client:
        dependency.held.clear()
        frozen = asyncio.ensure_future(readiness.check())
        await dependency.begun.wait()
        dependency.answers = True
        readiness.expected = 1
        asking = asyncio.ensure_future(client.get("/"))
        await readiness.all_wait.wait()
        assert not asking.done()
        dependency.held.set()  # the frozen round fails, for it asked before the answer changed
        assert (await asking).status == 200
        await frozen
        assert (dependency.asked, readiness.ready) == (2, True)
        assert (await client.get("/")).status == 200
        assert dependency.asked == 2


async def test_requests_that_wait_while_a_dependency_is_down_share_one_round() -> None:
    dependency = _Dependency()
    readiness, client = _door_on(dependency)
    async with client:
        dependency.held.clear()
        frozen = asyncio.ensure_future(readiness.check())
        await dependency.begun.wait()
        readiness.expected = 5
        asking = [asyncio.ensure_future(client.get("/")) for _ in range(5)]
        await readiness.all_wait.wait()
        assert (await client.get(READY_PATH)).status == 503  # it waits for nothing
        dependency.held.set()
        assert [answer.status for answer in await asyncio.gather(*asking)] == [503] * 5
        await frozen
        assert dependency.asked == 2


async def test_a_request_that_waits_begins_no_round_once_the_door_stops() -> None:
    dependency = _Dependency()
    readiness, client = _door_on(dependency)
    async with client:
        dependency.held.clear()
        interval = asyncio.ensure_future(readiness.run(0))
        await dependency.begun.wait()
        readiness.expected = 1
        asking = asyncio.ensure_future(client.get("/"))
        await readiness.all_wait.wait()
        interval.cancel()
        assert (await asking).status == 503
        assert dependency.asked == 1
        with pytest.raises(asyncio.CancelledError):
            await interval
