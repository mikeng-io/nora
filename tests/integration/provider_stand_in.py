"""A stand-in for a provider's OpenID Connect sign-in, for Kratos in a container to talk to.

It knows whoever a test says is there and asks nobody for anything: `approve` is the person
pressing «allow» on the provider's page.
"""

from __future__ import annotations

import base64
import hashlib
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.integration.managed_ory import _free_loopback_port

CLIENT_ID, CLIENT_SECRET = "generated-client", "generated-client-secret"


@dataclass
class ProviderStandIn:
    port: int
    away: bool = False
    audience: str = CLIENT_ID
    asked: list[dict[str, str]] = field(default_factory=list)
    _codes: dict[str, tuple[str, dict[str, str]]] = field(default_factory=dict)
    _key: Any = field(default_factory=lambda: rsa.generate_private_key(65537, 2048), repr=False)

    @property
    def issuer(self) -> str:
        return f"http://host.docker.internal:{self.port}"

    def approve(self, url: str, account: str) -> dict[str, str]:
        """What the provider sends the browser back with once `account` allowed the sign-in."""
        assert url.startswith(f"{self.issuer}/authorize?"), url
        query = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        self.asked.append(query)
        code = uuid.uuid4().hex
        self._codes[code] = (account, query)
        return {"code": code, "state": query["state"]}

    async def _discovery(self, _request: web.Request) -> web.Response:
        if self.away:
            return web.Response(status=502)
        return web.json_response({
            "issuer": self.issuer, "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token", "jwks_uri": f"{self.issuer}/keys",
            "response_types_supported": ["code"], "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
        })

    async def _keys(self, _request: web.Request) -> web.Response:
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key(), as_dict=True)
        return web.json_response({"keys": [{**public, "kid": "one", "alg": "RS256", "use": "sig"}]})

    async def _token(self, request: web.Request) -> web.Response:
        if self.away:
            return web.Response(status=502)
        form = await request.post()
        granted = self._codes.pop(str(form.get("code")), None)
        if granted is None:
            return web.json_response({"error": "invalid_grant"}, status=400)
        account, query = granted
        digest = hashlib.sha256(str(form.get("code_verifier", "")).encode()).digest()
        proved = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if "code_challenge" in query and proved != query["code_challenge"]:
            return web.json_response({"error": "invalid_grant"}, status=400)
        now = int(time.time())
        token = jwt.encode(
            {"iss": self.issuer, "aud": self.audience, "sub": account,
             "iat": now, "exp": now + 300},
            self._key, algorithm="RS256", headers={"kid": "one"})
        return web.json_response({"access_token": uuid.uuid4().hex, "token_type": "bearer",
                                  "expires_in": 300, "id_token": token,
                                  "scope": query.get("scope", "")})


@asynccontextmanager
async def provider_stand_in(port: int) -> AsyncIterator[ProviderStandIn]:
    stand_in = ProviderStandIn(port)
    app = web.Application()
    app.router.add_get("/.well-known/openid-configuration", stand_in._discovery)
    app.router.add_get("/keys", stand_in._keys)
    app.router.add_post("/token", stand_in._token)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        # Every interface, because a container on Linux reaches the host by its bridge address.
        await web.TCPSite(runner, "0.0.0.0", port).start()
        yield stand_in
    finally:
        await runner.cleanup()


def free_port() -> int:
    return _free_loopback_port()
