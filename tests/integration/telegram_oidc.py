"""A stand-in for `oauth.telegram.org`, which signs real ID tokens with a key of its own.

It has the endpoints and the claims of https://core.telegram.org/bots/telegram-login: the token
endpoint takes the client by Basic, a code once, and only with the proof key it was asked for with.
`approve` is somebody pressing «Accept» there; `/auth` is that page for a real browser.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import html
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric import rsa

CLIENT_ID, CLIENT_SECRET = "7000000001", "generated-telegram-client-secret"
ISSUER = "https://oauth.telegram.org"


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class TelegramOidc:
    """`changes` go into the next token's claims, where None takes one out; `signs` chooses how it
    is signed: `RS256` as published, `another key` under the published name, `HS256` or `none`."""

    changes: dict[str, Any] = field(default_factory=dict)
    signs: str = "RS256"
    away: str = ""  # a path that answers 502, or `silent`: nothing until it `speaks`, then 502
    speaks: asyncio.Event = field(default_factory=asyncio.Event)
    used_codes_still_count: bool = False
    asked: list[str] = field(default_factory=list)
    people: dict[str, int] = field(default_factory=dict)  # whom the page offers, by name
    _codes: dict[str, tuple[int, dict[str, str]]] = field(default_factory=dict)
    _private: rsa.RSAPrivateKey = field(default_factory=_key)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/auth", self._page)
        app.router.add_post("/token", self._token)
        app.router.add_get("/.well-known/jwks.json", self._keys)
        return app

    def approve(self, url: str, account: int) -> dict[str, str]:
        """What the browser comes back with once `account` accepted."""
        asked = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        assert urlsplit(url).path == "/auth"
        assert (asked["client_id"], asked["response_type"]) == (CLIENT_ID, "code")
        assert asked["code_challenge_method"] == "S256"
        code = uuid.uuid4().hex
        self._codes[code] = (account, asked)
        return {"code": code, "state": asked["state"]}

    async def _page(self, request: web.Request) -> web.Response:
        back = request.query["redirect_uri"]
        links = [(f"Accept as {name}", self.approve(str(request.url), account))
                 for name, account in self.people.items()]
        links.append(("Cancel", {"error": "access_denied", "state": request.query["state"]}))
        return web.Response(content_type="text/html", text="".join(
            f'<p><a href="{html.escape(back + "?" + urlencode(query))}">{html.escape(said)}</a></p>'
            for said, query in links))

    async def _down(self, request: web.Request) -> bool:
        self.asked.append(request.path)
        if self.away == "silent":
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.speaks.wait(), 30)
            return True
        return self.away == request.path

    async def _token(self, request: web.Request) -> web.Response:
        if await self._down(request):
            return web.Response(status=502)
        client = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if request.headers.get("Authorization") != f"Basic {client}":
            return web.json_response({"error": "invalid_client"}, status=401)
        form = await request.post()
        code = str(form.get("code"))
        account, asked = self._codes.get(code, (0, {}))
        if not self.used_codes_still_count:
            self._codes.pop(code, None)
        digest = hashlib.sha256(str(form.get("code_verifier")).encode()).digest()
        if (not account or form.get("grant_type") != "authorization_code"
                or form.get("redirect_uri") != asked["redirect_uri"]
                or base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                != asked["code_challenge"]):
            return web.json_response({"error": "invalid_grant"}, status=400)
        return web.json_response({
            "access_token": uuid.uuid4().hex, "token_type": "Bearer", "expires_in": 3600,
            "id_token": self._signed(account, asked)})

    def _signed(self, account: int, asked: dict[str, str]) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER, "aud": CLIENT_ID, "sub": "another-number", "iat": now,
            "exp": now + 3600, "nonce": asked["nonce"],
            **({"id": str(account), "name": "Somebody", "preferred_username": "somebody"}
               if "profile" in asked["scope"].split() else {}),
            **self.changes}
        claims = {name: value for name, value in claims.items() if value is not None}
        named = {"kid": "oidc-1"}
        if self.signs == "none":
            return jwt.encode(claims, None, algorithm="none", headers=named)  # type: ignore[arg-type]
        if self.signs == "HS256":  # with what anybody can read, the published key
            return jwt.encode(claims, self._published()["n"], "HS256", headers=named)
        key = self._private if self.signs == "RS256" else _key()
        return jwt.encode(claims, key, algorithm="RS256", headers=named)

    def _published(self) -> dict[str, Any]:
        return {**jwt.algorithms.RSAAlgorithm.to_jwk(self._private.public_key(), as_dict=True),
                "alg": "RS256", "kid": "oidc-1"}

    async def _keys(self, request: web.Request) -> web.Response:
        if await self._down(request):
            return web.Response(status=502)
        return web.json_response({"keys": [
            {"kty": "EC", "crv": "P-256", "alg": "ES256", "kid": "oidc-es256-1", "use": "sig",
             "x": "AA", "y": "AA"},
            self._published()]})
