"""A song's picture from the track source's one picture host: asked for once, never from where a
redirect leads, and only a JPEG of a sane size is taken."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.infra.music.ytdlp_source import YtDlpSource
from nora.music.adapters import sound
from nora.music.adapters.sound import (
    MOST_PICTURE_BYTES,
    PICTURES_AT_ONCE,
    PICTURES_KEPT,
    SourceSounds,
)

JPEG = b"\xff\xd8\xff" + b"p" * 40_000


def _locator(name: str) -> str:
    return f"https://www.youtube.com/watch?v={name}"


class _Local(YtDlpSource):
    """The real track source, whose picture host is the local server."""

    def __init__(self, base: str) -> None:
        super().__init__()
        self._base = base

    def picture_at(self, locator: str) -> str | None:
        at = super().picture_at(locator)
        return at and at.replace("https://i.ytimg.com/vi/", self._base)


async def _serve(aiohttp_server: Any) -> tuple[str, list[str]]:
    asked: list[str] = []

    async def _handle(request: web.Request) -> web.StreamResponse:
        name = request.path.split("/")[1]
        asked.append(name)
        if name == "moved":
            raise web.HTTPFound("/song/mqdefault.jpg")
        if name == "broken":
            assert request.transport is not None
            request.transport.close()
        body = {"page": b"<svg onload=alert(1)>", "heavy": JPEG[:3] + b"p" * MOST_PICTURE_BYTES}
        return web.Response(body=body.get(name, JPEG), status=404 if name == "gone" else 200,
                            content_type="image/jpeg")

    app = web.Application()
    app.router.add_get("/{tail:.*}", _handle)
    return str((await aiohttp_server(app)).make_url("/")), asked


@pytest.mark.parametrize("locator", [
    _locator("../../evil"), _locator("a/b"), _locator("a%2F..%2Fb"), _locator("a?x=1"),
    _locator(""), _locator("a%0Ab"), "https://rr1.googlevideo.com/videoplayback?id=1",
])
def test_an_address_that_names_no_plain_track_has_no_picture(locator: str) -> None:
    assert YtDlpSource().picture_at(locator) is None


def test_a_track_whose_picture_is_asked_for_is_asked_of_the_picture_host() -> None:
    assert YtDlpSource().picture_at(_locator("dQw4w9WgXcQ")) == (
        "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg")


async def test_a_picture_is_fetched_once_and_the_one_unused_longest_is_let_go(
    aiohttp_server: Any,
) -> None:
    base, asked = await _serve(aiohttp_server)
    async with aiohttp.ClientSession() as session:
        source = SourceSounds(_Local(base), session)
        assert await source.picture(_locator("song")) == JPEG
        for n in range(PICTURES_KEPT - 1):
            await source.picture(_locator(f"other{n}"))
        assert await source.picture(_locator("song")) == JPEG
        assert asked.count("song") == 1
        await source.picture(_locator("one-more"))
        await source.picture(_locator("song"))
        await source.picture(_locator("other0"))
    assert (asked.count("song"), asked.count("other0")) == (1, 2)


@pytest.mark.parametrize("name", ["gone", "moved", "page", "heavy", "broken"])
async def test_what_is_not_a_small_jpeg_from_that_host_is_no_picture(
    aiohttp_server: Any, name: str,
) -> None:
    base, asked = await _serve(aiohttp_server)
    async with aiohttp.ClientSession() as session:
        assert await SourceSounds(_Local(base), session).picture(_locator(name)) is None
    assert set(asked) == {name}


async def test_a_host_that_hangs_is_given_up_and_never_asked_for_more_than_a_few_at_once(
    aiohttp_server: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting = most = 0

    async def _hang(request: web.Request) -> web.StreamResponse:
        nonlocal waiting, most
        waiting += 1
        most = max(most, waiting)
        try:
            await asyncio.sleep(30)
        finally:
            waiting -= 1
        raise AssertionError("it was waited for")

    app = web.Application()
    app.router.add_get("/{tail:.*}", _hang)
    base = str((await aiohttp_server(app)).make_url("/"))
    assert sound._PICTURE_FETCH.total == 8
    monkeypatch.setattr(sound, "_PICTURE_FETCH", aiohttp.ClientTimeout(total=0.3))
    async with aiohttp.ClientSession() as session:
        source = SourceSounds(_Local(base), session)
        got = await asyncio.wait_for(asyncio.gather(*(
            source.picture(_locator(f"song{n}")) for n in range(PICTURES_AT_ONCE + 4))), 10)
    assert (set(got), most) == ({None}, PICTURES_AT_ONCE)
