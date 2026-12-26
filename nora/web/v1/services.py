"""Nora's own services on the private door: who each is, by what recognises its credential, and
the contracts it may reach. Nora holds recognisers only; a recogniser is never a credential."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable, Callable, Iterable, Sequence

from aiohttp import web

from nora.domain.api import (
    CONTRACT_NAMES,
    SERVICE_CREDENTIAL_PREFIX,
    Caller,
    CallerKind,
    ContractName,
    ServiceRegistration,
    recognise_services,
    recogniser_digest,
)

from .body import CALLER_KEY
from .operations import OperationRoute
from .responses import not_found

_CREDENTIAL_RE = re.compile(rf"^{SERVICE_CREDENTIAL_PREFIX}[A-Za-z0-9_-]{{43}}$")


def _digest(credential: str) -> bytes:
    return hashlib.sha256(credential.encode("ascii")).digest()


def issue_service_credential() -> tuple[str, str]:
    """A new service credential, 256 random bits, and the recogniser Nora keeps for it."""
    credential = SERVICE_CREDENTIAL_PREFIX + secrets.token_urlsafe(32)
    return credential, "sha256:" + _digest(credential).hex()


def recogniser_of(credential: str) -> str:
    """What recognises `credential`, for a process that holds both ends of one; raises when it is
    no service credential."""
    if not _CREDENTIAL_RE.fullmatch(credential):
        raise ValueError("not a credential `nora auth service` issued")
    return "sha256:" + _digest(credential).hex()


class Services:
    """The registered services, each with what recognises its credential, as
    `recognise_services` accepts them, and the recogniser of the operator's credential at this
    server, where the operator has one."""

    def __init__(
        self, registered: Iterable[tuple[ServiceRegistration, str]] = (), *,
        operator: str | None = None,
    ) -> None:
        self._entries = recognise_services(registered)
        self._operator = None if operator is None else recogniser_digest("the operator", operator)
        if any(digest == self._operator for digest, _ in self._entries):
            raise ValueError("a service and the operator share one credential")

    def __repr__(self) -> str:
        return f"Services({', '.join(r.name for _, r in self._entries)})"

    def __bool__(self) -> bool:
        return bool(self._entries) or self._operator is not None

    @property
    def names(self) -> tuple[str, ...]:
        """Which services are registered."""
        return tuple(registration.name for _, registration in self._entries)

    def identify(self, authorization: str | None) -> Caller | None:
        """The service or the operator whose credential this bearer is, else `None`. Every
        recogniser is compared in constant time, so how long it takes says nothing of which one,
        if any, matched."""
        if not authorization or not authorization.startswith("Bearer "):
            return None
        credential = authorization[len("Bearer "):]
        if not _CREDENTIAL_RE.fullmatch(credential):
            return None
        presented = _digest(credential)
        found: Caller | None = None
        for digest, registration in self._entries:
            if hmac.compare_digest(presented, digest):
                found = Caller(kind=CallerKind.SERVICE, service=registration)
        if self._operator is not None and hmac.compare_digest(presented, self._operator):
            found = Caller(kind=CallerKind.OPERATOR)
        return found

    def check_served(
        self, operations: Sequence[OperationRoute], collections: Iterable[str],
    ) -> None:
        """Refuse a registered kind that no given operation route serves, and a registered
        `contract.collection` that is not among `collections`."""
        kinds = {f"{o.contract.value}.{spec.kind}" for o in operations for spec in o.kinds}
        for _, registration in self._entries:
            for what, named, served in (
                    ("kind", registration.kinds, kinds),
                    ("collection", registration.collections or frozenset(), set(collections))):
                if unserved := sorted(named - served):
                    raise ValueError(f"service {registration.name!r} names {what} "
                                     f"{unserved[0]!r}, which this server does not serve")


@web.middleware
async def service_reach(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """A service reaches only the contracts and collections it is registered for. A query names
    its collection in its body, so its view asks, and an operation's owner knows its caller."""
    caller: Caller | None = request.get(CALLER_KEY)
    if caller is not None and caller.service is not None:
        parts = request.path.split("/")
        if len(parts) > 2 and parts[1] == "v1" and parts[2] in CONTRACT_NAMES:
            contract, service = ContractName(parts[2]), caller.service
            by_owner = len(parts) < 4 or parts[3] in ("queries", "operations")
            if not (service.reaches(contract) if by_owner else service.reads(contract, parts[3])):
                return not_found()
    return await handler(request)
