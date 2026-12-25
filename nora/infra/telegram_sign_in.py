"""Telegram's own sign-in, as an OpenID Connect client: an authorization code with a proof key,
whose ID token says which account somebody holds. https://core.telegram.org/bots/telegram-login

There is no user info endpoint. No code, token or account enters a log, error, metric or trace.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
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
#: Which claim each complaint of the library is about, since its own words may hold what was said.
_WRONG: dict[type[Exception], str] = {
    jwt.InvalidIssuerError: "iss", jwt.InvalidAudienceError: "aud",
    jwt.ExpiredSignatureError: "exp", jwt.InvalidIssuedAtError: "iat",
    jwt.ImmatureSignatureError: "iat"}
#: Telegram's documentation shows `id` as a number; its tokens carry it as text.
_NUMBER = re.compile(r"[1-9][0-9]{0,18}", re.ASCII)
#: How far its clock and this one may be apart.
_LEEWAY_SECONDS = 30
#: A token or its keys take a few thousand bytes.
_LONGEST_ANSWER = 256 * 1024


class _AwayError(Exception):
    """Telegram gave no answer that can be judged; the message holds nothing it said."""


class _UnfitError(Exception):
    """An ID token that does not fit; the message names what does not, never what it said."""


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
            return complete(), Identifier(
                "telegram", "user_id", str(self._account_in(token, keys, nonce)))
        except _UnfitError as exc:
            log.warning("an ID token from telegram is refused: %s", exc)
            return denied("refused"), None

    async def _ask(self, method: str, path: str, **sent: Any) -> tuple[int, dict[str, Any]]:
        async with self._session.request(
                method, f"{self.address}{path}", allow_redirects=False, **sent) as answer:
            status, body = answer.status, b""
            async for part in answer.content.iter_chunked(8192):
                body += part
                if len(body) > _LONGEST_ANSWER:
                    raise _AwayError("its answer is too long")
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

    def _account_in(self, token: str, keys: list[Any], nonce: str) -> int:
        """The account the token is for, once its signature and every claim are right."""
        try:
            named = jwt.get_unverified_header(token).get("kid")
            key = next((key for key in keys if isinstance(key, dict) and key.get("kid") == named
                        and key.get("kty") == "RSA"), None)
            if key is None:
                raise _UnfitError(f"signed with no {_ALGORITHM} key that telegram shows")
            told: dict[str, Any] = jwt.decode(
                token, jwt.PyJWK(key, algorithm=_ALGORITHM), algorithms=[_ALGORITHM],
                audience=self._client_id, issuer=ISSUER, leeway=_LEEWAY_SECONDS,
                options={"require": list(_CLAIMS), "strict_aud": True})
        except jwt.MissingRequiredClaimError as exc:
            # The signature is right by now, so all that is missing can be told at once.
            told = jwt.decode(token, options={"verify_signature": False})
            raise _UnfitError(", ".join(
                name for name in (*_CLAIMS, "id") if not told.get(name))
                + " missing") from exc
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            wrong = _WRONG.get(type(exc))
            raise _UnfitError(f"{wrong} wrong" if wrong else type(exc).__name__) from exc
        said, account = told["nonce"], told.get("id")
        if not isinstance(said, str) or not hmac.compare_digest(said.encode(), nonce.encode()):
            raise _UnfitError("nonce wrong")
        if account is None:
            raise _UnfitError("id missing")
        if isinstance(account, str) and _NUMBER.fullmatch(account):
            account = int(account)
        if type(account) is not int or account <= 0:
            raise _UnfitError("id wrong")
        return account
