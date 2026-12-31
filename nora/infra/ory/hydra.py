"""Ory Hydra admin client: the issuer of client sign-ins, which knows no person.

An unknown challenge or an inactive token is `denied`; no answer is `unavailable`. Hydra
accepts a used challenge again: single use holds where the browser redeems the verifier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from yarl import URL

from nora.domain.authentication import (
    Approval,
    ClientClass,
    ClientSignIn,
    ConsentRequest,
    IssuedToken,
)
from nora.domain.managed import Outcome, complete, denied, unavailable
from nora.infra.ory.http import HttpStatus, OrySession, request
from nora.infra.ory.kratos import _parse_timestamp, _path, _valid_token_text

APPROVAL_MARK = "nora_approved"  # set at consent, carried by every token of that approval
_ALL_KINDS = "all"
# An app's consent leaves the list of a person's client sign-ins after this many seconds. It is
# none, and Hydra otherwise lists it for ever: enough of them would make that list unreadable.
_APP_LISTED_SECONDS = 1
# One person's approvals, a page at a time; more pages than this is an issuer gone wrong.
_PAGE_SIZE, _MOST_PAGES = "250", 20
# A 401 is Hydra's word on a request that has expired: its admin side asks no caller who they are.
_REFUSED = {200: HttpStatus.OK, 400: HttpStatus.DENIED, 401: HttpStatus.DENIED,
            404: HttpStatus.DENIED, 410: HttpStatus.DENIED}
# An S256 challenge as RFC 7636 has it. Hydra drops a parameter that holds a ";", which is kept
# here, so one that is anything else may be one the issuer never saw.
_S256_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
# Where a request comes in at the issuer, by the grant that begins there.
_BEGINS: tuple[tuple[str, Literal["device", "code"]], ...] = (
    ("/oauth2/device/verify", "device"), ("/oauth2/auth", "code"))
_CODE_TOKEN = "authorization_code_grant_access_token_lifespan"  # noqa: S105 — a field's name
# A duration as Go writes one, in whole seconds: 12h0m0s, 30m0s, 45s.
_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(\d+)s")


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


def _mark(approval: Approval) -> dict[str, Any]:
    kinds = _ALL_KINDS if approval.kinds is None else sorted(approval.kinds)
    return {APPROVAL_MARK: {"sign_in": approval.sign_in_id, "name": approval.claimed_name,
                            "ended": approval.ended, "kinds": kinds,
                            "client_class": approval.client_class.value}}


def _parse_mark(claims: Any) -> Approval | None:
    """The approval Nora recorded, or None: a mark not fully understood approves nothing."""
    mark = claims.get(APPROVAL_MARK) if isinstance(claims, dict) else None
    if not isinstance(mark, dict):
        return None
    sign_in_id, name, ended = mark.get("sign_in"), mark.get("name"), mark.get("ended")
    if not isinstance(sign_in_id, str) or not sign_in_id.strip():
        return None
    if not isinstance(name, str) or type(ended) is not int:
        return None
    said = mark.get("client_class")
    client_class = next((known for known in ClientClass if known.value == said), None)
    if client_class is None:
        return None
    kinds = mark.get("kinds")
    if kinds == _ALL_KINDS and client_class is not ClientClass.MCP:
        return Approval(sign_in_id, name, ended, client_class)
    named = _strings(kinds) if isinstance(kinds, list) else None
    return None if named is None else Approval(
        sign_in_id, name, ended, client_class, frozenset(named))


def _parse_sign_in(item: Any, subject: str) -> tuple[bool, ClientSignIn | None]:
    """Whether the consent reads as one of `subject`'s, and its client sign-in, if Nora's."""
    if not isinstance(item, dict) or not isinstance(item.get("session"), dict):
        return False, None
    asked = item.get("consent_request")
    if not isinstance(asked, dict) or asked.get("subject") != subject:
        return False, None
    approval = _parse_mark(item["session"].get("access_token"))
    if approval is None:
        return True, None
    handled = _parse_timestamp(item.get("handled_at"))
    if approval.sign_in_id != item.get("consent_request_id") or handled is None:
        return False, None
    return True, ClientSignIn(approval, handled)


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
    if type(issued_at) is not int or type(expires) is not int or expires < issued_at:
        return None
    return IssuedToken(subject=subject, client_id=client_id, audience=audience,
                       lifetime=timedelta(seconds=expires - issued_at),
                       approval=_parse_mark(body.get("ext")))


def _parse_lifetime(value: Any) -> timedelta | None:
    stated = _DURATION.fullmatch(value) if isinstance(value, str) else None
    if stated is None:
        return None
    hours, minutes, seconds = (int(part or 0) for part in stated.groups())
    return timedelta(hours=hours, minutes=minutes, seconds=seconds)


def _asked_of(request_url: Any) -> tuple[str | None, bool]:
    """Where a request names to be sent back to, and whether by PKCE's S256; twice is not said."""
    if not isinstance(request_url, str):
        return None, False
    asked = parse_qs(urlsplit(request_url).query, keep_blank_values=True)
    if "request" in asked or "request_uri" in asked:  # an object of its own may say otherwise
        return None, False
    back, challenge = asked.get("redirect_uri", []), asked.get("code_challenge", [])
    return (back[0] if len(back) == 1 else None,
            len(challenge) == 1 and _S256_CHALLENGE.fullmatch(challenge[0]) is not None
            and asked.get("code_challenge_method") == ["S256"])


def _begun(
    request_url: Any,
) -> tuple[Literal["device", "code"] | None, bool, tuple[str, ...]]:
    """By which grant a request began, whether it names a way back, and the servers it names."""
    if not isinstance(request_url, str):
        return None, True, ()
    came = urlsplit(request_url)  # with whatever a link to the issuer held
    asked = parse_qs(came.query, keep_blank_values=True)
    return (next((grant for path, grant in _BEGINS if came.path.endswith(path)), None),
            not asked.keys().isdisjoint(("redirect_uri", "request", "request_uri")),
            tuple(asked.get("resource", ())))


def _parse_consent(body: Any) -> ConsentRequest | None:
    if not isinstance(body, dict) or not isinstance(body.get("client"), dict):
        return None
    client = body["client"]
    subject, client_id = body.get("subject"), client.get("client_id")
    request_id = body.get("consent_request_id")
    if not isinstance(request_id, str) or not request_id.strip():
        return None
    name = client.get("client_name") or ""
    scopes = _strings(body.get("requested_scope"))
    audience = _strings(body.get("requested_access_token_audience"))
    grants, redirects = _strings(client.get("grant_types")), _strings(client.get("redirect_uris"))
    responses, registered = _strings(client.get("response_types")), _strings(
        client.get("audience"))
    if not isinstance(subject, str) or not isinstance(client_id, str) or not client_id:
        return None
    if not isinstance(name, str) or None in (
            scopes, audience, grants, redirects, responses, registered):
        return None
    token_lifetime = _parse_lifetime(client.get(_CODE_TOKEN))
    own_lifespans = any(key.endswith("_lifespan") and value is not None
                        and not (key == _CODE_TOKEN and token_lifetime)
                        for key, value in client.items())
    sent_back_to, proof_key = _asked_of(body.get("request_url"))
    begun_by, names_return, resources = _begun(body.get("request_url"))
    return ConsentRequest(
        request_id=request_id, subject=subject, client_id=client_id, client_name=name,
        scopes=scopes or (),
        audience=audience or (), grant_types=grants or (), redirect_uris=redirects or (),
        public=client.get("token_endpoint_auth_method") == "none",
        own_lifespans=own_lifespans, token_lifetime=token_lifetime, response_types=responses or (),
        # A sector of its own choosing would let one client be told another's numbers. Hydra
        # itself lets no pairwise client have access tokens that can be read.
        pairwise=client.get("subject_type") == "pairwise"
        and not client.get("sector_identifier_uri"),
        sent_back_to=sent_back_to, proof_key=proof_key, begun_by=begun_by,
        names_return=names_return, resources=resources, registered_for=registered or ())


@dataclass(frozen=True)
class HydraClient:
    """Calls on Hydra's private admin listener, which only Nora reaches."""

    session: OrySession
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

    async def register_for(self, *, client_id: str, audience: tuple[str, ...]) -> Outcome:
        """`PATCH` the audiences in the client's registration, and nothing else of it."""
        result = await request(
            self.session, "PATCH", _path(self.admin_url, "admin", "clients", client_id),
            json_body=[{"op": "add", "path": "/audience", "value": list(audience)}],
            timeout_seconds=self.timeout_seconds, expected=_REFUSED,
        )
        if result.status is HttpStatus.DENIED:
            return denied("refused")
        if result.status is not HttpStatus.OK or not isinstance(result.body, dict):
            return unavailable(result.detail or "malformed-body")
        held = _strings(result.body.get("audience")) or ()
        return complete() if set(audience) <= set(held) else unavailable("not-registered")

    async def accept_consent(
        self, *, challenge: str, scopes: tuple[str, ...], audience: tuple[str, ...],
        approved_with: str, approval: Approval,
    ) -> tuple[Outcome, str | None]:
        """Grant `scopes` for `audience`, remembered so it is listed and can be ended, and
        mark its tokens with `approval`; `approved_with` names the approving session."""
        return await self._put("consent", "accept", challenge, {
            "grant_scope": list(scopes),
            "grant_access_token_audience": list(audience),
            "remember": True,
            "context": {"approved_with": approved_with},
            "session": {"access_token": _mark(approval)},
        })

    async def accept_app(self, *, challenge: str, name: str) -> tuple[Outcome, str | None]:
        """Tell the app who somebody is: their number, which Hydra makes, and `name` where they
        have one. No audience, no renewal and no mark of an approval, and nothing remembered."""
        return await self._put("consent", "accept", challenge, {
            "grant_scope": ["openid"],
            "grant_access_token_audience": [],
            "remember": False,
            "remember_for": _APP_LISTED_SECONDS,
            "session": {"id_token": {"name": name} if name else {}},
        })

    async def refuse_consent(self, *, challenge: str) -> tuple[Outcome, str | None]:
        """Refuse the waiting client sign-in."""
        return await self._put("consent", "reject", challenge, {
            "error": "access_denied", "error_description": "The person refused.",
        })

    async def client_sign_ins(
        self, *, subject: str,
    ) -> tuple[Outcome, tuple[ClientSignIn, ...] | None]:
        """Every client sign-in `subject` approved and has not ended."""
        found: list[ClientSignIn] = []
        page: dict[str, str] = {}
        for _ in range(_MOST_PAGES):
            result = await request(
                self.session, "GET", self._sign_ins_url(),
                params={"subject": subject, "page_size": _PAGE_SIZE, **page},
                timeout_seconds=self.timeout_seconds, expected={200: HttpStatus.OK},
            )
            if result.status is not HttpStatus.OK or not isinstance(result.body, list):
                return unavailable(result.detail or "malformed-body"), None
            for item in result.body:
                understood, sign_in = _parse_sign_in(item, subject)
                if not understood:
                    return unavailable("malformed-body"), None
                if sign_in is not None:
                    found.append(sign_in)
            if result.next_page is None:
                return complete(), tuple(found)
            page = {"page_token": result.next_page}
        return unavailable("too-many-pages"), None

    async def end_client_sign_in(self, *, sign_in_id: str) -> Outcome:
        """End one client sign-in and every token of it. Hydra ends it whoever approved it and
        answers alike when there is none, so the caller checks whose it is and reads back."""
        if not sign_in_id.strip():
            return denied("invalid-sign-in")
        return await self._end({"consent_request_id": sign_in_id})

    async def end_app(self, *, subject: str, client_id: str) -> Outcome:
        """End what an app was told of `subject`, whenever that was, and every token of it. One the
        browser has not come back with yet is not there to end: Hydra records it only then."""
        return await self._end({"subject": subject, "client": client_id})

    async def _end(self, which: dict[str, str]) -> Outcome:
        result = await request(
            self.session, "DELETE", self._sign_ins_url(), params=which,
            timeout_seconds=self.timeout_seconds, expected={204: HttpStatus.OK},
        )
        return complete() if result.status is HttpStatus.OK else unavailable(result.detail)

    def _sign_ins_url(self) -> URL:
        return _path(self.admin_url, "admin", "oauth2", "auth", "sessions", "consent")
