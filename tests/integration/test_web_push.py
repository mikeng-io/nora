"""One notice against a push service that listens on this machine: what it is sent, how each of
its answers is read, and that no private address and no redirect is followed."""

from __future__ import annotations

import asyncio
import re
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import jwt
import pytest
from aiohttp import web
from aiohttp.abc import AbstractResolver
from cryptography.hazmat.primitives.asymmetric import ec

from nora.conversation import WebPush
from nora.infra.push_keys import load_private_key, new_key_pair
from tests.integration.tls import server_and_trust

CONTACT = "https://portal.example"
HOST = "push.invalid"


@dataclass
class _Service:
    port: int = 0
    trust: Any = None
    status: int = 201
    location: str | None = None
    drop: bool = False
    silent: asyncio.Event | None = None
    seen: list[tuple[str, dict[str, str], bytes]] = field(default_factory=list)

    @property
    def address(self) -> str:
        return f"https://{HOST}:{self.port}/send/device"

    async def answer(self, request: web.Request) -> web.Response:
        self.seen.append((request.path, dict(request.headers), await request.read()))
        if self.silent is not None:
            await self.silent.wait()
        if self.drop and request.transport is not None:
            request.transport.abort()
        headers = {} if self.location is None else {"Location": self.location}
        return web.Response(status=self.status, headers=headers)


class _Here(AbstractResolver):
    """Every name is this machine."""

    async def resolve(self, host: str, port: int = 0, family: Any = socket.AF_INET) -> Any:
        return [{"hostname": host, "host": "127.0.0.1", "port": port, "family": socket.AF_INET,
                 "proto": 0, "flags": 0}]

    async def close(self) -> None:
        return None


@pytest.fixture
async def service(tmp_path: Any) -> AsyncIterator[_Service]:
    found = _Service()
    serving, found.trust = server_and_trust(tmp_path, HOST)
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", found.answer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=serving)
    await site.start()
    found.port = runner.addresses[0][1]
    yield found
    await runner.cleanup()


def _push(service: _Service, **timeouts: float) -> tuple[WebPush, str]:
    public, private = new_key_pair()
    return WebPush(
        key=load_private_key(private, public=public), contact=CONTACT,
        **{"timeout_seconds": 5.0, **timeouts},
        connector=lambda: aiohttp.TCPConnector(resolver=_Here(), ssl=service.trust)), public


async def test_a_notice_is_empty_signed_for_its_service_and_names_nobody(service: _Service) -> None:
    push, public = _push(service)
    assert await push.ring(service.address) == "told"
    (path, headers, body), = service.seen
    assert path == "/send/device" and body == b"" and headers["Content-Length"] == "0"
    assert int(headers["TTL"]) > 0 and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", headers["Topic"])
    assert not re.search("nora|wrote|message", headers["Topic"], re.IGNORECASE)
    scheme, _, rest = headers["Authorization"].partition(" ")
    token, key = (part.strip()[2:] for part in rest.split(","))
    assert scheme == "vapid" and key == public
    raw = jwt.utils.base64url_decode(public)
    claims = jwt.decode(token, ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw),
                        algorithms=["ES256"], audience=f"https://{HOST}:{service.port}")
    assert claims["sub"] == CONTACT and set(claims) == {"aud", "sub", "exp"}


@pytest.mark.parametrize(("status", "sent"), [
    (200, "told"), (201, "told"), (404, "gone"), (410, "gone"), (429, "away"), (500, "away"),
    (503, "away"), (400, "refused"), (403, "refused"), (413, "refused")])
async def test_each_answer_of_the_service_is_read_for_what_it_says(
    service: _Service, status: int, sent: str,
) -> None:
    service.status = status
    push, _ = _push(service)
    assert await push.ring(service.address) == sent


async def test_a_redirect_is_not_followed(service: _Service) -> None:
    service.status, service.location = 307, f"https://{HOST}:{service.port}/elsewhere"
    push, _ = _push(service)
    assert await push.ring(service.address) == "refused"
    assert [path for path, _, _ in service.seen] == ["/send/device"]


async def test_a_connection_that_breaks_after_the_notice_is_uncertain(service: _Service) -> None:
    service.drop = True
    push, _ = _push(service)
    assert await push.ring(service.address) == "uncertain"


async def test_a_service_that_took_the_notice_and_never_answers_is_uncertain(
    service: _Service,
) -> None:
    service.silent = asyncio.Event()
    push, _ = _push(service, timeout_seconds=2.0)
    try:
        assert await push.ring(service.address) == "uncertain"
        assert len(service.seen) == 1
    finally:
        service.silent.set()


async def test_a_connection_that_is_never_made_is_away_long_before_the_whole_limit(
    service: _Service,
) -> None:
    held: list[Any] = []
    mute = await asyncio.start_server(lambda _, w: held.append(w), "127.0.0.1", 0)
    port = mute.sockets[0].getsockname()[1]
    push, _ = _push(service, timeout_seconds=60.0, connect_seconds=0.3)
    try:
        async with asyncio.timeout(20):  # it takes the connection and never speaks TLS
            assert await push.ring(f"https://{HOST}:{port}/send/device") == "away"
    finally:
        for writer in held:
            writer.close()
        mute.close()


async def test_a_proxy_named_in_the_environment_is_not_used(
    service: _Service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    push, _ = _push(service)
    assert await push.ring(service.address) == "told"


async def test_a_service_nobody_reaches_is_away(service: _Service) -> None:
    push, _ = _push(service)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    assert await push.ring(f"https://{HOST}:{port}/send/device") == "away"


async def test_a_name_that_points_into_a_private_network_is_never_called(
    service: _Service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    public, private = new_key_pair()
    guarded = WebPush(key=load_private_key(private, public=public), contact=CONTACT)

    async def _private(*_: Any, **__: Any) -> Any:
        return await _Here().resolve(HOST, service.port)

    monkeypatch.setattr(aiohttp.TCPConnector, "_resolve_host", _private)
    assert await guarded.ring(service.address) == "refused"
    assert service.seen == []
    push, _ = _push(service)  # the same address is called where the guard is absent
    assert await push.ring(service.address) == "told"
