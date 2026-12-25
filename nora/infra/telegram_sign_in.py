"""Telegram's own sign-in, as an OpenID Connect client: an authorization code with a proof key,
whose ID token says which account somebody holds. https://core.telegram.org/bots/telegram-login

There is no user info endpoint. No code, token or account enters a log, error, metric or trace.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from typing import Any
from urllib.parse import urlencode

import aiohttp
import jwt

from nora.domain.identity import Identifier
from nora.domain.managed import Outcome, complete, denied, unavailable

log = logging.getLogger("nora.infra.telegram_sign_in")

ISSUER = "https://oauth.telegram.org"
#: What Telegram signs with unless its owner chose another in @BotFather; no other is taken.
_ALGORITHM = "RS256"
_CLAIMS = ("iss", "aud", "exp", "iat", "nonce")
#: How far its clock and this one may be apart.
_LEEWAY_SECONDS = 30


class _AwayError(Exception):
    """Telegram gave no answer that can be judged; the message holds nothing it said."""


class TelegramSignIn:
    """One Telegram Login client, which sends a browser back to `redirect_url` alone."""

    issuer = ISSUER
    #: Where Telegram is asked, which is where its tokens say they are from.
    address = ISSUER

    def __init__(
        self, session: aiohttp.ClientSession, *, client_id: str, client_secret: str,
        redirect_url: str, timeout_seconds: float,
    ) -> None:
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_url = redirect_url
        self._timeout = timeout_seconds

    def page(self, *, state: str, nonce: str, challenge: str) -> str:
        return f"{self.address}/auth?" + urlencode({
            "client_id": self._client_id, "redirect_uri": self._redirect_url,
            "response_type": "code",
            "scope": "openid profile",  # `id`, the account Nora holds, comes with `profile`
            "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256"})

    async def account(
        self, *, code: str, verifier: str, nonce: str,
    ) -> tuple[Outcome, Identifier | None]:
        try:
            async with asyncio.timeout(self._timeout):
                token = await self._token(code, verifier)
                if token is None:
                    return denied("refused"), None
                keys = await self._keys()
        except (TimeoutError, aiohttp.ClientError, OSError, _AwayError) as exc:
            log.warning("sign-in at telegram is unavailable: %s",
                        exc if isinstance(exc, _AwayError) else type(exc).__name__)
            return unavailable("telegram-away"), None
        try:
            told = self._read(token, keys)
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            log.warning("an ID token from telegram is refused: %s", type(exc).__name__)
            return denied("refused"), None
        said = told["nonce"]
        if not isinstance(said, str) or not hmac.compare_digest(said.encode(), nonce.encode()):
            log.warning("an ID token from telegram is refused: it answers another request")
            return denied("refused"), None
        account = told.get("id")
        if type(account) is not int or account <= 0:
            log.error("telegram's ID token does not say which account it is for: nobody can sign "
                      "in there")
            return denied("refused"), None
        return complete(), Identifier("telegram", "user_id", str(account))

    async def _ask(self, method: str, path: str, **sent: Any) -> tuple[int, dict[str, Any]]:
        async with self._session.request(
                method, f"{self.address}{path}", allow_redirects=False, **sent) as answer:
            status, body = answer.status, await answer.read()
        try:
            found = json.loads(body)
        except ValueError:
            found = None
        return status, found if isinstance(found, dict) else {}

    async def _token(self, code: str, verifier: str) -> str | None:
        """The ID token `code` is good for, or None when Telegram says that it is good for none."""
        status, body = await self._ask(
            "POST", "/token", headers={
                "Authorization": aiohttp.encode_basic_auth(self._client_id, self._client_secret)},
            data={"grant_type": "authorization_code", "code": code, "client_id": self._client_id,
                  "redirect_uri": self._redirect_url, "code_verifier": verifier})
        if status == 400 and body.get("error") == "invalid_grant":
            return None
        token = body.get("id_token")
        if status != 200 or not isinstance(token, str):
            refused = "refuses this client" if body.get("error") == "invalid_client" else "answers"
            raise _AwayError(f"its token endpoint {refused} ({status})")
        return token

    async def _keys(self) -> list[Any]:
        status, body = await self._ask("GET", "/.well-known/jwks.json")
        keys = body.get("keys")
        if status != 200 or not isinstance(keys, list) or not keys:
            raise _AwayError(f"it shows no keys ({status})")
        return keys

    def _read(self, token: str, keys: list[Any]) -> dict[str, Any]:
        """What the token says once its signature, issuer, client and time are right."""
        named = jwt.get_unverified_header(token).get("kid")
        key = next((key for key in keys if isinstance(key, dict) and key.get("kid") == named
                    and key.get("kty") == "RSA"), None)
        if key is None:
            raise ValueError("signed with no key of Telegram's")
        said: dict[str, Any] = jwt.decode(
            token, jwt.PyJWK(key, algorithm=_ALGORITHM), algorithms=[_ALGORITHM],
            audience=self._client_id, issuer=ISSUER, leeway=_LEEWAY_SECONDS,
            options={"require": list(_CLAIMS), "strict_aud": True})
        return said
