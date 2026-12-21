"""Ory Hydra admin client: the issuer of client sign-ins, which knows no person.

An unknown challenge or an inactive token is `denied`; no answer is `unavailable`. Hydra
accepts a used challenge again: single use holds where the browser redeems the verifier.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import aiohttp

from nora.domain.authentication import ConsentRequest, IssuedToken
from nora.domain.managed import Outcome, complete, denied, unavailable
from nora.infra.ory.http import HttpStatus, request
from nora.infra.ory.kratos import _path, _valid_token_text

APPROVAL_MARK = "nora_approved"  # set at consent, carried by every token of that approval
_REFUSED = {200: HttpStatus.OK, 400: HttpStatus.DENIED, 404: HttpStatus.DENIED,
            410: HttpStatus.DENIED}


def _redirect(body: Any) -> str | None:
    target = body.get("redirect_to") if isinstance(body, dict) else None
    if isinstance(target, str) and target.startswith(("http://", "https://")):
        return target
    return None


def _strings(value: Any) -> tuple[str, ...] | None:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return tuple(value)


def _parse_token(body: Any) -> IssuedToken | None:
    if not isinstance(body, dict):
        return None
    subject, client_id = body.get("sub"), body.get("client_id")
    audience = _strings(body.get("aud"))
    if not isinstance(subject, str) or not subject.strip() or audience is None:
        return None
    if not isinstance(client_id, str) or not client_id.strip():
        return None
    issued_at, expires = body.get("iat"), body.get("exp")
    if not isinstance(issued_at, int) or not isinstance(expires, int) or expires < issued_at:
        return None
    ext = body.get("ext")
    approved = isinstance(ext, dict) and ext.get(APPROVAL_MARK) is True
    return IssuedToken(subject=subject, client_id=client_id, audience=audience,
                       lifetime=timedelta(seconds=expires - issued_at), approved=approved)


def _parse_consent(body: Any) -> ConsentRequest | None:
    if not isinstance(body, dict) or not isinstance(body.get("client"), dict):
        return None
    client = body["client"]
    subject, client_id = body.get("subject"), client.get("client_id")
    name = client.get("client_name") or ""
    scopes = _strings(body.get("requested_scope"))
    audience = _strings(body.get("requested_access_token_audience"))
    grants, redirects = _strings(client.get("grant_types")), _strings(client.get("redirect_uris"))
    if not isinstance(subject, str) or not isinstance(client_id, str) or not client_id:
        return None
    if not isinstance(name, str) or None in (scopes, audience, grants, redirects):
        return None
    own_lifespans = any(key.endswith("_lifespan") and value is not None
                        for key, value in client.items())
    return ConsentRequest(
        subject=subject, client_id=client_id, client_name=name, scopes=scopes or (),
        audience=audience or (), grant_types=grants or (), redirect_uris=redirects or (),
        public=client.get("token_endpoint_auth_method") == "none",
        own_lifespans=own_lifespans)


@dataclass(frozen=True)
class HydraClient:
    """Calls on Hydra's private admin listener, which only Nora reaches."""

    session: aiohttp.ClientSession
    admin_url: str
    timeout_seconds: float = 5.0

    async def introspect(self, token: str) -> tuple[Outcome, IssuedToken | None]:
        """`POST /admin/oauth2/introspect`. An inactive token, or one that is not an access
        token, is denied; a malformed answer is unavailable."""
        if not _valid_token_text(token):
            return denied("invalid-token"), None
        result = await request(
            self.session, "POST", _path(self.admin_url, "admin", "oauth2", "introspect"),
            form_body={"token": token}, timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK},
        )
        if result.status is not HttpStatus.OK or not isinstance(result.body, dict):
            return unavailable(result.detail or "malformed-body"), None
        active = result.body.get("active")
        if active is False:
            return denied("inactive"), None
        if active is not True:
            return unavailable("malformed-body"), None
        if result.body.get("token_use") != "access_token":
            return denied("not-an-access-token"), None
        parsed = _parse_token(result.body)
        if parsed is None:
            return unavailable("malformed-body"), None
        return complete(), parsed

    async def _put(
        self, flow: str, action: str, challenge: str, body: dict[str, Any],
    ) -> tuple[Outcome, str | None]:
        if not _valid_token_text(challenge):
            return denied("invalid-challenge"), None
        result = await request(
            self.session, "PUT",
            _path(self.admin_url, "admin", "oauth2", "auth", "requests", flow, action),
            params={f"{flow}_challenge": challenge}, json_body=body,
            timeout_seconds=self.timeout_seconds, expected=_REFUSED,
        )
        if result.status is HttpStatus.DENIED:
            return denied("refused"), None
        if result.status is not HttpStatus.OK:
            return unavailable(result.detail), None
        target = _redirect(result.body)
        if target is None:
            return unavailable("malformed-body"), None
        return complete(), target

    async def accept_code(self, *, challenge: str, user_code: str) -> tuple[Outcome, str | None]:
        """Join the browser to the waiting device request whose code the person typed."""
        if not _valid_token_text(user_code):
            return denied("invalid-code"), None
        return await self._put("device", "accept", challenge, {"user_code": user_code})

    async def accept_login(self, *, challenge: str, subject: str) -> tuple[Outcome, str | None]:
        """Tell the issuer who is signed in. Nothing is remembered: each sign-in asks again."""
        return await self._put(
            "login", "accept", challenge, {"subject": subject, "remember": False})

    async def consent_request(self, *, challenge: str) -> tuple[Outcome, ConsentRequest | None]:
        """`GET` the waiting consent request: whom the issuer was told, and the client asking."""
        if not _valid_token_text(challenge):
            return denied("invalid-challenge"), None
        result = await request(
            self.session, "GET",
            _path(self.admin_url, "admin", "oauth2", "auth", "requests", "consent"),
            params={"consent_challenge": challenge}, timeout_seconds=self.timeout_seconds,
            expected=_REFUSED,
        )
        if result.status is HttpStatus.DENIED:
            return denied("refused"), None
        if result.status is not HttpStatus.OK:
            return unavailable(result.detail), None
        parsed = _parse_consent(result.body)
        if parsed is None:
            return unavailable("malformed-body"), None
        return complete(), parsed

    async def accept_consent(
        self, *, challenge: str, scopes: tuple[str, ...], audience: tuple[str, ...],
        approved_with: str,
    ) -> tuple[Outcome, str | None]:
        """Grant `scopes` for `audience`, remembered so it is listed and can be ended, and
        mark its tokens as approved; `approved_with` names the approving session."""
        return await self._put("consent", "accept", challenge, {
            "grant_scope": list(scopes),
            "grant_access_token_audience": list(audience),
            "remember": True,
            "context": {"approved_with": approved_with},
            "session": {"access_token": {APPROVAL_MARK: True}},
        })

    async def refuse_consent(self, *, challenge: str) -> tuple[Outcome, str | None]:
        """Refuse the waiting client sign-in."""
        return await self._put("consent", "reject", challenge, {
            "error": "access_denied", "error_description": "The person refused.",
        })
