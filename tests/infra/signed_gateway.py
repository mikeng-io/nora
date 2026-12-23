"""An AWS API Gateway as far as its lock goes. It works each signature out again from the request as
it arrived, by AWS's written rules and with none of its library's code, and passes on what it lets
in. The rules: docs.aws.amazon.com/IAM/latest/UserGuide/reference_sigv-create-signed-request.html.
"""

from __future__ import annotations

import hashlib
import hmac
import posixpath
import re
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote

import aiohttp
import pytest
from aiohttp import web
from yarl import URL

from nora.infra.aws import role_signer
from nora.infra.ory import KratosClient, KratosPublicClient, SignedSession
from tests.unit.s3_wire import REGION, SECRET, TOKEN, FakeAws, made_up_role

SERVICE = "execute-api"
_AUTHORIZATION = re.compile(
    r"AWS4-HMAC-SHA256 Credential=(\w+)/(\d{8})/([\w-]+)/([\w-]+)/aws4_request, "
    r"SignedHeaders=([a-z0-9;-]+), Signature=([0-9a-f]{64})")


@dataclass(frozen=True)
class Call:
    """One request as it arrived: `target` is the path and the query of its first line."""

    method: str
    target: str
    headers: Mapping[str, str]
    body: bytes = b""


def _escaped(text: str) -> str:
    return quote(text, safe="-_.~")


def canonical_request(call: Call, signed: Iterable[str]) -> str:
    """What both sides hash. The path is escaped once more than it was sent, as every service but
    S3 has it; a query is read and escaped anew, where `+` is a plus and never a space."""
    path, _, query = call.target.partition("?")
    tidy = posixpath.normpath(path) + ("/" if path.endswith("/") and path != "/" else "")
    pairs = sorted(tuple(_escaped(unquote(part)) for part in pair.partition("=")[::2])
                   for pair in query.split("&") if pair)
    said = {name.lower(): " ".join(value.split()) for name, value in call.headers.items()}
    return "\n".join([
        call.method, quote(tidy, safe="/-_.~"), "&".join(f"{k}={v}" for k, v in pairs),
        *(f"{name}:{said[name]}" for name in signed), "", ";".join(signed),
        hashlib.sha256(call.body).hexdigest()])


def signature(call: Call, signed: Iterable[str], *, secret: str, when: str, scope: str) -> str:
    """The signature over `call`; `scope` is `date/region/service`."""
    key = f"AWS4{secret}".encode()
    for part in (*scope.split("/"), "aws4_request"):
        key = hmac.digest(key, part.encode(), "sha256")
    hashed = hashlib.sha256(canonical_request(call, signed).encode()).hexdigest()
    text = "\n".join(["AWS4-HMAC-SHA256", when, f"{scope}/aws4_request", hashed])
    return hmac.digest(key, text.encode(), "sha256").hex()


def refusal(call: Call, *, secret: str = SECRET, token: str = TOKEN) -> str:
    """Why this call is not let in, or nothing."""
    said = {name.lower(): value for name, value in call.headers.items()}
    found = _AUTHORIZATION.fullmatch(said.get("authorization", ""))
    if not found:
        return "not signed"
    _key, day, region, service, names, given = found.groups()
    when, signed = said.get("x-amz-date", ""), names.split(";")
    if (region, service, day) != (REGION, SERVICE, when[:8]):
        return "signed for something else"
    sent = datetime.strptime(when, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    if abs(datetime.now(UTC) - sent) > timedelta(minutes=5):
        return "signed at another time"
    if said.get("x-amz-security-token") != token:
        return "another session"
    owed = {"host"} | {n for n in said if n.startswith("x-amz-") or n == "content-type"}
    if not owed <= set(signed) or signed != sorted(signed):
        return "a header that must be signed is not"
    ours = signature(call, signed, secret=secret, when=when, scope=f"{day}/{region}/{service}")
    return "" if hmac.compare_digest(ours, given) else "the signature does not match"


#: Answers a call that was let in, given the door and the rest of its target.
Behind = Callable[[str, str, Call], Awaitable[web.Response]]


@dataclass
class Gateway:
    behind: Behind
    let_in: list[Call] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)

    def doors(self) -> set[str]:
        return {call.target.split("/")[1] for call in self.let_in}

    async def answer(self, request: web.Request) -> web.Response:
        call = Call(request.method, request.raw_path, dict(request.headers), await request.read())
        if why := refusal(call):
            self.refused.append(why)
            return web.json_response({"message": "Forbidden"}, status=403)
        self.let_in.append(call)
        _, door, rest = call.target.split("/", 2)
        return await self.behind(door, f"/{rest}", call)


def passed_on(http: aiohttp.ClientSession, doors: Mapping[str, str]) -> Behind:
    """Hand each call to the service behind its door as it came, without what let it in."""

    async def _pass_on(door: str, rest: str, call: Call) -> web.Response:
        if door not in doors:
            return web.json_response({"message": "Not Found"}, status=404)
        headers = {name: value for name, value in call.headers.items() if not name.lower(
            ).startswith(("host", "authorization", "x-amz-", "accept-encoding", "content-length"))}
        async with http.request(
                call.method, URL(doors[door] + rest, encoded=True), headers=headers,
                data=call.body or None, allow_redirects=False) as answered:
            kept = {name: answered.headers[name] for name in ("Content-Type", "Location", "Link")
                    if name in answered.headers}
            return web.Response(status=answered.status, body=await answered.read(), headers=kept)

    return _pass_on


@asynccontextmanager
async def listening(gateway: Gateway, tls: ssl.SSLContext | None = None) -> AsyncIterator[int]:
    """The gateway's port on this machine."""
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", gateway.answer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=tls).start()
        yield runner.addresses[0][1]
    finally:
        await runner.cleanup()


@dataclass(frozen=True)
class Signed:
    """Calls signed by a made-up role, the gateway they go to and its address."""

    calls: SignedSession
    gateway: Gateway
    base: str
    aws: FakeAws


@asynccontextmanager
async def signed_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, http: aiohttp.ClientSession, behind: Behind,
    *, first_keys_last: float = 3600.0,
) -> AsyncIterator[Signed]:
    aws, gateway = made_up_role(monkeypatch, tmp_path), Gateway(behind)
    # Keys that end this soon are renewed once more before the signer is there.
    aws.credentials = [first_keys_last, first_keys_last, 3600.0]
    async with listening(gateway) as port:
        yield Signed(SignedSession(http, await role_signer(REGION, SERVICE)), gateway,
                     f"http://127.0.0.1:{port}", aws)


@asynccontextmanager
async def reached(
    request: pytest.FixtureRequest, http: aiohttp.ClientSession, *, public_url: str,
    admin_url: str,
) -> AsyncIterator[tuple[KratosPublicClient, KratosClient]]:
    """Kratos's two clients: straight to it, or through the gateway when the parameter says so."""
    if "gateway" not in request.param:
        yield KratosPublicClient(http, public_url), KratosClient(http, admin_url)
        return
    behind = passed_on(http, {"kratos-public": public_url, "kratos-admin": admin_url})
    async with signed_calls(
            request.getfixturevalue("monkeypatch"), request.getfixturevalue("tmp_path"), http,
            behind) as signed:
        yield (KratosPublicClient(signed.calls, f"{signed.base}/kratos-public"),
               KratosClient(signed.calls, f"{signed.base}/kratos-admin"))
        assert signed.gateway.refused == []
