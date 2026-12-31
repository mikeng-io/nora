"""The issuer's hand-offs to Nora on the public door, and the resource metadata naming it.

Hydra sends the browser to the portal's pages; each page posts here with the browser's own
session. A hand-off is accepted only with that cookie and the portal's exact origin, so no
other client, and no other site, can answer the issuer for a person.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Annotated, Any, TypeVar

from aiohttp import web
from aiohttp.typedefs import Middleware
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from yarl import URL

from nora.domain.api import Caller
from nora.domain.authentication import App
from nora.domain.managed import OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.app.client_sign_in import (
    Grantable,
    HandOff,
    InAUnit,
    answer_login,
    decide_consent,
    describe_consent,
    return_host,
    take_code,
)
from nora.people.app.fresh_proof import FreshProof
from nora.people.domain.sessions import Issuer
from nora.web.v1 import CALLER_KEY, COOKIE_AUTH_KEY, read_bounded_body

log = logging.getLogger("nora.people.issuer")

HAND_OFF_PREFIX = "/v1/sign-in/issuer"
RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
Origin = tuple[str, str | None, int | None]
_NO_STORE = {"Cache-Control": "no-store"}

Challenge = Annotated[str, Field(min_length=1, max_length=4096)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    challenge: Challenge


_B = TypeVar("_B", bound=_Body)


class CodeHandOff(_Body):
    """The code the person typed from their own terminal."""

    user_code: Annotated[str, Field(min_length=1, max_length=64)]


class LoginHandOff(_Body):
    """The issuer asks who is signed in."""


class ConsentHandOff(_Body):
    """The page asks which client is waiting, to name it; an app is answered at once."""


class ConsentDecision(_Body):
    """The person's answer to the client they were shown."""

    client_id: Annotated[str, Field(min_length=1, max_length=256)]
    approve: bool
    # The `contract.kind` operations the client may submit; left out, those it asked for, which is
    # every one of theirs for a command line that named none.
    kinds: list[str] | None = None


def _origin(url: str) -> Origin:
    parsed = URL(url)
    return parsed.scheme, parsed.host, parsed.port


def _answer(hand_off: HandOff, issuer_origin: Origin) -> web.Response:
    status = hand_off.outcome.status
    if status is OutcomeStatus.COMPLETE and hand_off.asked is not None:
        asked = hand_off.asked
        back, kinds, named = asked.sent_back_to, hand_off.kinds, hand_off.client_class
        return web.json_response({
            "client": {"id": asked.client_id, "name": asked.client_name},
            "client_class": None if named is None else named.value,
            "return_host": None if back is None else return_host(back),
            "kinds": None if kinds is None else sorted(kinds),
            "scopes": list(asked.scopes),
        }, headers=_NO_STORE)
    if status is OutcomeStatus.COMPLETE and hand_off.redirect_to is not None:
        # The page follows this answer, so nothing that leads elsewhere is ever given. A browser
        # takes a backslash for a slash and may read another host there than is read here.
        if "\\" in hand_off.redirect_to or _origin(hand_off.redirect_to) != issuer_origin:
            log.error("the issuer leads on to an origin that is not [api.public] issuer_url")
            return web.json_response({"error": "unavailable"}, status=503, headers=_NO_STORE)
        return web.json_response({"redirect_to": hand_off.redirect_to}, headers=_NO_STORE)
    if hand_off.missing is not None:
        return web.json_response(hand_off.missing.refusal(), status=403, headers=_NO_STORE)
    if status is OutcomeStatus.DENIED:
        return web.json_response({"error": "refused"}, status=403, headers=_NO_STORE)
    return web.json_response({"error": "unavailable"}, status=503, headers=_NO_STORE)


def _view(
    model: type[_B], portal_origin: str, issuer_origin: Origin,
    act: Callable[[Caller, _B], Awaitable[HandOff]],
) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def _handle(request: web.Request) -> web.Response:
        if request.get(COOKIE_AUTH_KEY) is not True:
            return web.json_response({"error": "unauthorized"}, status=401, headers=_NO_STORE)
        origins = request.headers.getall("Origin", [])
        if len(origins) != 1 or origins[0] != portal_origin:
            return web.json_response({"error": "forbidden"}, status=403, headers=_NO_STORE)
        raw = await read_bounded_body(request, limit=8192)
        if raw is None:
            return web.json_response({"error": "payload_too_large"}, status=413,
                                     headers=_NO_STORE)
        try:
            parsed: Any = json.loads(raw.decode("utf-8"))
            body = model.model_validate(parsed)
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
            return web.json_response({"error": "bad_request"}, status=400, headers=_NO_STORE)
        try:
            hand_off = await act(request[CALLER_KEY], body)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging inputs
            log.error("issuer hand-off failed: %s", type(exc).__name__)
            return web.json_response({"error": "unavailable"}, status=503, headers=_NO_STORE)
        return _answer(hand_off, issuer_origin)

    return _handle


def register_issuer_hand_offs(
    app: web.Application, *, issuer: Issuer, fresh_proof: FreshProof, portal_origin: str,
    issuer_url: str, audience: str, bindings: BindingStore, grantable: Grantable,
    apps: Sequence[App] = (), in_a_unit: InAUnit | None = None,
) -> None:
    """Serve the issuer's hand-offs, which lead only to `issuer_url`, behind the door's own check of
    the browser's session. An approval names no operation that `grantable` does not give its class.
    `apps` are those the installation names, for whoever is `in_a_unit`."""

    async def _code(caller: Caller, body: CodeHandOff) -> HandOff:
        return await take_code(caller, challenge=body.challenge, user_code=body.user_code,
                               issuer=issuer)

    async def _login(caller: Caller, body: LoginHandOff) -> HandOff:
        return await answer_login(caller, challenge=body.challenge, issuer=issuer)

    async def _consent(caller: Caller, body: ConsentHandOff) -> HandOff:
        return await describe_consent(caller, challenge=body.challenge, issuer=issuer,
                                      bindings=bindings, apps=apps, in_a_unit=in_a_unit,
                                      audience=audience, grantable=grantable)

    async def _decision(caller: Caller, body: ConsentDecision) -> HandOff:
        return await decide_consent(
            caller, challenge=body.challenge, client_id=body.client_id, approve=body.approve,
            issuer=issuer, audience=audience, missing_step=fresh_proof.missing_step,
            bindings=bindings, kinds=None if body.kinds is None else frozenset(body.kinds),
            apps=apps, grantable=grantable,
        )

    origin = _origin(issuer_url)
    app.router.add_post(
        f"{HAND_OFF_PREFIX}/code", _view(CodeHandOff, portal_origin, origin, _code))
    app.router.add_post(
        f"{HAND_OFF_PREFIX}/login", _view(LoginHandOff, portal_origin, origin, _login))
    app.router.add_post(
        f"{HAND_OFF_PREFIX}/consent", _view(ConsentHandOff, portal_origin, origin, _consent))
    app.router.add_post(
        f"{HAND_OFF_PREFIX}/decision", _view(ConsentDecision, portal_origin, origin, _decision))


def resource_metadata(*, resource: str, issuer_url: str) -> Middleware:
    """A middleware, placed before the door's, that answers OAuth's protected-resource
    metadata to anyone: it names this Nora and her issuer, and nothing else."""
    document = {
        "resource": resource,
        "authorization_servers": [issuer_url],
        "bearer_methods_supported": ["header"],
    }

    @web.middleware
    async def _metadata(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        if request.method == "GET" and request.path == RESOURCE_METADATA_PATH:
            return web.json_response(document)
        return await handler(request)

    return _metadata
