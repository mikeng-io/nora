"""The public door's closing runs every close whatever fails, and its health paths can carry no
route of the door's own."""

from __future__ import annotations

import logging

import pytest
from aiohttp import web

from nora.app.public_door import PublicDoorError, close_each
from nora.app.public_door_process import LIVE_PATH, READY_PATH, Readiness, with_health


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
