"""Kratos v26.2.0's sign-in at an outside provider, driven as an API client.

A browser never reaches Kratos: it is sent to the provider, comes back to the portal, and Nora
hands Kratos what it brought. Kratos keeps the state, the PKCE verifier and the client's secret.
No code, state, token or account enters a log, error, metric or trace.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import aiohttp

from nora.domain.authentication import (
    HELD_BY_ANOTHER,
    PROVIDER_NOT_CONFIGURED,
    HeldAccounts,
    ProviderAccounts,
    ProviderFlow,
    ProviderIdentity,
    SessionCodes,
)
from nora.domain.managed import Outcome, complete, denied, unavailable
from nora.infra.ory.http import HttpResult, HttpStatus, request
from nora.infra.ory.kratos import _parse_timestamp, _path, _valid_token_text

log = logging.getLogger("nora.infra.ory.kratos_providers")

# Kratos tells these refusals from its own faults only by their words.
_CLOSED = "Registration is not allowed because it was disabled."
_FOREIGN_STATE = "Unable to complete OpenID Connect flow because the state parameter is invalid."
_CODE_SPENT = 'oauth2: "invalid_grant"'
_NEXT = re.compile(r'[?&]page_token=([^&>]+)[^>]*>;\s*rel="next"')
_PAGE_SIZE = 250


def _error(body: Any) -> dict[str, Any]:
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _refused(result: HttpResult) -> Outcome:
    """Whether Kratos refused what the browser brought, or could not judge it."""
    error = _error(result.body)
    message = error.get("message")
    if result.status is HttpStatus.DENIED and error:
        return denied("refused")
    if result.status is HttpStatus.CONFLICT and (
            error.get("reason") == _FOREIGN_STATE
            or (isinstance(message, str) and message.startswith(_CODE_SPENT))):
        return denied("refused")
    return unavailable(result.detail)


def _parse_held(body: Any) -> tuple[str | None, str, HeldAccounts] | None:
    """One identity's external id, its own id and the accounts that sign it in."""
    if not isinstance(body, dict):
        return None
    identity, external_id = body.get("id"), body.get("external_id")
    credentials = body.get("credentials") or {}
    if (not isinstance(identity, str) or not identity or not isinstance(credentials, dict)
            or not (external_id is None or isinstance(external_id, str))):
        return None
    if "oidc" not in credentials:
        return external_id, identity, HeldAccounts(frozenset(), None)
    held = credentials["oidc"]
    named = held.get("identifiers") if isinstance(held, dict) else None
    changed_at = _parse_timestamp(held.get("updated_at")) if isinstance(held, dict) else None
    if changed_at is None or not (named is None or isinstance(named, list)):
        return None
    accounts: set[tuple[str, str]] = set()
    for name in named or ():
        provider, colon, subject = name.partition(":") if isinstance(name, str) else ("", "", "")
        if not provider or not colon or not subject:
            return None
        accounts.add((provider, subject))
    return external_id, identity, HeldAccounts(frozenset(accounts), changed_at)


@dataclass(frozen=True)
class KratosProviderClient:
    """The login flow on the public listener, and the accounts that sign people in on the admin
    one."""

    session: aiohttp.ClientSession
    public_url: str
    admin_url: str
    timeout_seconds: float = 5.0
    api_key: str | None = field(default=None, repr=False)

    async def _public(
        self, method: str, *segments: str, params: dict[str, str],
        expected: dict[int, HttpStatus], json_body: Any = None,
    ) -> HttpResult:
        return await request(
            self.session, method, _path(self.public_url, *segments), params=params,
            json_body=json_body, timeout_seconds=self.timeout_seconds, expected=expected)

    async def begin(self, provider: str) -> tuple[Outcome, ProviderFlow | None]:
        """A login flow whose session is handed over by a code pair, and the provider's page."""
        begun = await self._public(
            "GET", "self-service", "login", "api",
            params={"return_session_token_exchange_code": "true"},
            expected={200: HttpStatus.OK})
        flow = begun.body if isinstance(begun.body, dict) else {}
        flow_id, exchange_code = flow.get("id"), flow.get("session_token_exchange_code")
        if (begun.status is not HttpStatus.OK or not isinstance(flow_id, str)
                or not isinstance(exchange_code, str) or not _valid_token_text(flow_id)
                or not _valid_token_text(exchange_code)):
            return unavailable(begun.detail), None
        sent = await self._public(
            "POST", "self-service", "login", params={"flow": flow_id},
            json_body={"method": "oidc", "provider": provider},
            expected={422: HttpStatus.OK, 404: HttpStatus.ABSENT})
        if sent.status is HttpStatus.ABSENT:  # it has no such provider, or signs in at none
            return unavailable(PROVIDER_NOT_CONFIGURED), None
        url = sent.body.get("redirect_browser_to") if isinstance(sent.body, dict) else None
        if sent.status is not HttpStatus.OK or not isinstance(url, str) or not url:
            return unavailable(sent.detail), None
        return complete(), ProviderFlow(flow_id=flow_id, exchange_code=exchange_code, url=url)

    async def answer(self, *, flow_id: str, code: str, state: str) -> tuple[Outcome, str | None]:
        """Hand Kratos what the provider sent back; the second code of the session it opened."""
        back = await self._public(
            "GET", "self-service", "methods", "oidc", "callback",
            params={"code": code, "state": state},
            expected={303: HttpStatus.OK, 400: HttpStatus.CONFLICT,
                      **dict.fromkeys((401, 403, 404, 410), HttpStatus.DENIED)})
        if back.status is not HttpStatus.OK:
            return _refused(back), None
        returned = parse_qs(urlsplit(back.location or "").query).get("code", [])
        if len(returned) != 1:
            return await self._why(flow_id), None
        return complete(), returned[0]

    async def session_token(self, codes: SessionCodes) -> tuple[Outcome, str | None]:
        """Trade the code pair for the session's token; Kratos answers it again when asked."""
        traded = await self._public(
            "GET", "sessions", "token-exchange",
            params={"init_code": codes.exchange_code, "return_to_code": codes.return_code},
            expected={200: HttpStatus.OK, 404: HttpStatus.DENIED})
        if traded.status is not HttpStatus.OK:
            return _refused(traded), None
        token = traded.body.get("session_token") if isinstance(traded.body, dict) else None
        if not isinstance(token, str) or not _valid_token_text(token):
            return unavailable("missing-session-token"), None
        return complete(), token

    async def _why(self, flow_id: str) -> Outcome:
        """Why Kratos opened no session: an account nobody holds, or a fault of its own."""
        read = await self._public(
            "GET", "self-service", "login", "flows", params={"id": flow_id},
            expected={200: HttpStatus.OK})
        ui = read.body.get("ui") if isinstance(read.body, dict) else None
        messages = ui.get("messages") if isinstance(ui, dict) else None
        if isinstance(messages, list) and [
                item.get("text") for item in messages if isinstance(item, dict)] == [_CLOSED]:
            return denied("refused")
        return unavailable("sign-in-unfinished")

    async def accounts_of(self, person_id: str) -> tuple[Outcome, HeldAccounts | None]:
        """The accounts that sign this person in, and when they last changed."""
        result = await request(
            self.session, "GET",
            _path(self.admin_url, "admin", "identities", "by", "external", person_id),
            params={"include_credential": "oidc"}, api_key=self.api_key,
            timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 404: HttpStatus.ABSENT})
        if result.status is HttpStatus.ABSENT:
            return denied("absent"), None
        parsed = _parse_held(result.body) if result.status is HttpStatus.OK else None
        if parsed is None or parsed[0] != person_id:
            return unavailable(result.detail), None
        return complete(), parsed[2]

    async def all_accounts(self) -> tuple[Outcome, Mapping[str, ProviderIdentity] | None]:
        """Every identity's accounts by external id, read to the last page or not at all."""
        # ponytail: reads every identity each time; ask by account when there are thousands.
        everybody: dict[str, ProviderIdentity] = {}
        params = {"include_credential": "oidc", "page_size": str(_PAGE_SIZE)}
        while True:
            result = await request(
                self.session, "GET", _path(self.admin_url, "admin", "identities"),
                params=params, api_key=self.api_key, timeout_seconds=self.timeout_seconds,
                expected={200: HttpStatus.OK})
            if result.status is not HttpStatus.OK or not isinstance(result.body, list):
                return unavailable(result.detail), None
            for entry in result.body:
                parsed = _parse_held(entry)
                if parsed is None:
                    return unavailable("malformed-body"), None
                if parsed[0] is not None:
                    everybody[parsed[0]] = ProviderIdentity(parsed[1], parsed[2].accounts)
            following = _NEXT.search(result.link or "")
            token = unquote(following.group(1)) if following else None
            if token is None or token == params.get("page_token"):
                return complete(), everybody
            params = {**params, "page_token": token}

    async def replace_accounts(
        self, identity_id: str, *, person_id: str, accounts: ProviderAccounts,
    ) -> Outcome:
        """One call: Kratos answers with the identity as written, its other credentials kept. An
        account another identity holds is a conflict."""
        named = sorted(accounts)
        change: dict[str, Any] = {"op": "remove", "path": "/credentials/oidc"}
        if named:
            change = {"op": "add", "path": "/credentials/oidc", "value": {
                "type": "oidc", "identifiers": [f"{p}:{subject}" for p, subject in named],
                "config": {"providers": [
                    {"provider": p, "subject": subject} for p, subject in named]}}}
        result = await request(
            self.session, "PATCH", _path(self.admin_url, "admin", "identities", identity_id),
            json_body=[change], api_key=self.api_key, timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK, 409: HttpStatus.CONFLICT})
        if result.status is HttpStatus.CONFLICT:
            return denied(HELD_BY_ANOTHER)
        written = _parse_held(result.body) if result.status is HttpStatus.OK else None
        if written is None:
            return unavailable(result.detail)
        applied = written[0] == person_id and written[2].accounts == accounts
        return complete() if applied else unavailable("not-applied")

    async def remove_stranger(self, provider: str, account: str) -> Outcome:
        """Remove the identity holding this account when it has no external id: somebody who
        registered at Kratos by themselves. One with an external id is never touched."""
        found = await request(
            self.session, "GET", _path(self.admin_url, "admin", "identities"),
            params={"credentials_identifier": f"{provider}:{account}",
                    "include_credential": "oidc"},
            api_key=self.api_key, timeout_seconds=self.timeout_seconds,
            expected={200: HttpStatus.OK})
        if found.status is not HttpStatus.OK or not isinstance(found.body, list):
            return unavailable(found.detail)
        if not found.body:
            return complete()
        holder = _parse_held(found.body[0]) if len(found.body) == 1 else None
        if holder is None or (provider, account) not in holder[2].accounts:
            return unavailable("holder-unread")
        if holder[0] is not None:
            return denied(HELD_BY_ANOTHER)
        removed = await request(
            self.session, "DELETE", _path(self.admin_url, "admin", "identities", holder[1]),
            api_key=self.api_key, timeout_seconds=self.timeout_seconds,
            expected={204: HttpStatus.OK, 404: HttpStatus.ABSENT})
        if removed.status is HttpStatus.OK:
            log.warning("removed an identity Nora never made: it held an account of somebody she "
                        "admitted")
        elif removed.status is not HttpStatus.ABSENT:
            return unavailable(removed.detail)
        return complete()
