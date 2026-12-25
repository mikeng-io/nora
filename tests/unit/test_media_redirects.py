"""A media download follows a redirect only to an address it may read from."""

from __future__ import annotations

import pytest
from aiohttp import web

from nora.domain.media import MediaRef
from nora.platform.bridge import media as bounded
from nora.platform.discord.media import DiscordMediaSource
from nora.platform.instagram.media import InstagramMediaSource

PICTURE = b"\xff\xd8\xff\xe0 the picture"
# One loopback server under two names: the CDN's own, and one nobody allowed.
OWN, OTHER = "localhost", "127.0.0.1"


@pytest.fixture
async def cdn(aiohttp_server):
    """The server's port, and every path it was asked for, with the name it was asked by."""
    asked: list[tuple[str, str]] = []

    async def serve(request: web.Request) -> web.Response:
        asked.append((request.url.host or "", request.path))
        if request.path == "/picture":
            return web.Response(body=PICTURE)
        steps = {
            "/own": f"http://{OWN}:{request.url.port}/picture", "/relative": "/picture",
            "/other": f"http://{OTHER}:{request.url.port}/picture",
            "/private": f"http://10.0.0.1:{request.url.port}/picture",
            "/named": f"http://{OWN}@{OTHER}:{request.url.port}/picture",
            "/file": f"file://{OWN}/picture", "/loop": "/loop",
            "/twice": "/own", "/through": "/other",
        }
        return web.Response(status=302, headers={"Location": steps[request.path]})

    app = web.Application()
    app.router.add_get("/{path}", serve)
    server = await aiohttp_server(app)
    return server.port, asked


async def _fetch(platform: str, address: str):
    source = (DiscordMediaSource(cdn_base="http://unused.invalid", attachment_hosts={OWN})
              if platform == "discord" else InstagramMediaSource(attachment_host_suffixes={OWN}))
    return await source.fetch(ref=MediaRef(
        platform_id="2", media_type="image/jpeg", fetch_token=f"attachment:{address}"))


@pytest.mark.parametrize("platform", ["discord", "instagram"])
@pytest.mark.parametrize("path", ["/own", "/relative", "/twice"])
async def test_a_redirect_within_the_allowed_hosts_is_followed(cdn, platform, path):
    port, _ = cdn
    got = await _fetch(platform, f"http://{OWN}:{port}{path}")
    assert (got.available, got.data) == (True, PICTURE)


@pytest.mark.parametrize("platform", ["discord", "instagram"])
@pytest.mark.parametrize("path", ["/other", "/private", "/named", "/file", "/through"])
async def test_a_redirect_elsewhere_is_refused_before_it_is_asked(cdn, platform, path):
    port, asked = cdn
    got = await _fetch(platform, f"http://{OWN}:{port}{path}")
    assert (got.available, got.data, got.reason) == (False, b"", "bad_token")
    assert asked and all(host == OWN and path != "/picture" for host, path in asked)


@pytest.mark.parametrize("platform", ["discord", "instagram"])
async def test_a_redirect_that_never_ends_is_refused_after_a_few(cdn, platform):
    port, asked = cdn
    got = await _fetch(platform, f"http://{OWN}:{port}/loop")
    assert (got.available, got.reason) == (False, "bad_token")
    assert len(asked) == 4


async def test_the_zone_of_an_address_never_passes_for_an_allowed_name():
    got = await InstagramMediaSource(timeout_seconds=2).fetch(ref=MediaRef(
        platform_id="2", media_type="image/jpeg",
        fetch_token="attachment:https://[::1%.fbcdn.net]:9/picture"))  # noqa: S106 — an address
    assert (got.available, got.reason) == (False, "bad_token")


async def test_a_redirect_never_leaves_https(monkeypatch):
    asked: list[str] = []

    class Answer:
        status, content_length = 302, 0
        headers = {"Location": "http://a-cdn.example/picture"}  # noqa: RUF012 — one answer, never changed

        async def __aenter__(self): return self
        async def __aexit__(self, *_): return None

    class Session(Answer):
        def __init__(self, **_): pass

        def get(self, address, **_):
            asked.append(str(address))
            return Answer()

    monkeypatch.setattr(bounded.aiohttp, "ClientSession", Session)
    with pytest.raises(bounded.RefusedAddressError):
        await bounded.get_bounded("https://a-cdn.example/first", allowed=lambda _: True,
                                  timeout_seconds=5, max_bytes=10)
    assert asked == ["https://a-cdn.example/first"]
