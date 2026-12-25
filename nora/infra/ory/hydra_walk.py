"""One app's sign-in at Hydra's public side, made by Nora where no browser can make it."""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl, urlencode

import aiohttp
from yarl import URL

from nora.domain.authentication import App, AppRequest
from nora.domain.managed import Outcome, complete, unavailable
from nora.infra.ory.http import HttpStatus, request

log = logging.getLogger("nora.infra.ory.hydra_walk")

_LEADS_ON = {302: HttpStatus.OK, 303: HttpStatus.OK}
# What Hydra writes its challenges and codes with; anything else was put there by somebody.
_ITS_OWN = re.compile(r"[A-Za-z0-9._~=-]{1,4096}")


class HydraWalk:
    """The requests one browser would make, with cookies that only this walk has. No redirect is
    followed: each is read, and must lead exactly where that step leads."""

    def __init__(
        self, http: aiohttp.ClientSession, app: App, *, issuer_url: str, portal_origin: str,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._http, self._app, self._timeout = http, app, timeout_seconds
        self._auth = f"{issuer_url.removesuffix('/')}/oauth2/auth"
        self._pages = f"{portal_origin}/sign-in/issuer"
        self._state = secrets.token_urlsafe(24)

    async def begin(self, asked: AppRequest) -> tuple[Outcome, str | None]:
        """Make the app's request, with a state of Nora's own."""
        query = urlencode({
            "client_id": asked.client_id, "response_type": "code", "scope": "openid",
            "redirect_uri": asked.redirect_url, "state": self._state, "nonce": asked.nonce,
            "code_challenge": asked.code_challenge, "code_challenge_method": "S256"})
        return await self._said(
            f"{self._auth}?{query}", page=f"{self._pages}/login", name="login_challenge")

    async def to_consent(self, url: str) -> tuple[Outcome, str | None]:
        """Go on to the consent page."""
        return await self._said(url, page=f"{self._pages}/consent", name="consent_challenge")

    async def to_app(self, url: str) -> tuple[Outcome, str | None]:
        """Go on to the app's one address, which is read and never asked for."""
        page, _, own = self._app.redirect_url.partition("?")
        return await self._said(url, page=page, name="code", state=self._state,
                                own=parse_qsl(own, keep_blank_values=True))

    async def _said(
        self, url: str, *, page: str, name: str, state: str | None = None,
        own: Sequence[tuple[str, str]] = (),
    ) -> tuple[Outcome, str | None]:
        """The one `name` said on the way to `page`, beside `state` and the page's `own` query."""
        if url.partition("?")[0] != self._auth:
            return self._astray(name)
        result = await request(
            self._http, "GET", URL(url, encoded=True), timeout_seconds=self._timeout,
            expected=_LEADS_ON)
        if result.status is not HttpStatus.OK or result.location is None:
            return unavailable(result.detail or "no-location"), None
        where, _, query = result.location.partition("?")
        pairs = parse_qsl(query, keep_blank_values=True)
        found = [value for key, value in pairs if key == name]
        states = [value for key, value in pairs if key == "state"]
        if (where != page or len(found) != 1 or not _ITS_OWN.fullmatch(found[0])
                or (state is not None and states != [state])
                or any(pair not in pairs for pair in own)):
            return self._astray(name)
        return complete(), found[0]

    def _astray(self, name: str) -> tuple[Outcome, None]:
        # The address is not logged: whatever it holds is somebody's sign-in.
        log.error("the issuer did not lead the app %s to its %s; compare its client there and "
                  "[api.apps]", self._app.client_id, name)
        return unavailable("issuer-led-astray"), None


@asynccontextmanager
async def hydra_walk(
    app: App, *, issuer_url: str, portal_origin: str, timeout_seconds: float = 5.0,
) -> AsyncIterator[HydraWalk]:
    """A walk for `app`, whose connection and cookies end with it."""
    # An issuer tried on this machine is at a bare address, whose cookies a jar drops otherwise.
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
        yield HydraWalk(http, app, issuer_url=issuer_url, portal_origin=portal_origin,
                        timeout_seconds=timeout_seconds)
