"""The public door's closing runs every close whatever fails, and its health paths can carry no
route of the door's own."""

from __future__ import annotations

import pytest
from aiohttp import web

from nora.app.public_door import close_each
from nora.app.public_door_process import LIVE_PATH, READY_PATH, Readiness, with_health


async def test_a_close_that_fails_does_not_skip_the_others_and_is_raised() -> None:
    closed: list[str] = []

    async def first() -> None:
        closed.append("first")

    async def failing() -> None:
        closed.append("failing")
        raise OSError("generated close failure")

    async def last() -> None:
        closed.append("last")

    with pytest.raises(OSError, match="generated close failure"):
        await close_each((first, failing, last))

    assert closed == ["first", "failing", "last"]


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
