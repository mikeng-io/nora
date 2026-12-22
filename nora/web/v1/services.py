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
)

from .body import CALLER_KEY
from .operations import OperationRoute
from .responses import not_found

_CREDENTIAL_RE = re.compile(rf"^{SERVICE_CREDENTIAL_PREFIX}[A-Za-z0-9_-]{{43}}$")
_RECOGNISER_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _digest(credential: str) -> bytes:
    return hashlib.sha256(credential.encode("ascii")).digest()


def issue_service_credential() -> tuple[str, str]:
    """A new service credential, 256 random bits, and the recogniser Nora keeps for it."""
    credential = SERVICE_CREDENTIAL_PREFIX + secrets.token_urlsafe(32)
    return credential, "sha256:" + _digest(credential).hex()


class Services:
    """The registered services, each with what recognises its credential. Refuses a duplicate
    name, a missing or malformed recogniser and one credential shared by two services; no
    message names a recogniser."""

    def __init__(self, registered: Iterable[tuple[ServiceRegistration, str]] = ()) -> None:
        entries: list[tuple[bytes, ServiceRegistration]] = []
        names: dict[bytes, str] = {}
        for registration, recogniser in registered:
            name = registration.name
            if any(known.name == name for _, known in entries):
                raise ValueError(f"service {name!r} is registered twice")
            if not isinstance(recogniser, str) or not _RECOGNISER_RE.fullmatch(recogniser):
                raise ValueError(f"service {name!r}: its recogniser is missing or is not "
                                 "`sha256:` and 64 lowercase hex digits")
            digest = bytes.fromhex(recogniser.removeprefix("sha256:"))
            if digest in names:
                raise ValueError(f"services {names[digest]!r} and {name!r} share one credential")
            names[digest] = name
            entries.append((digest, registration))
        self._entries = tuple(entries)

    def __repr__(self) -> str:
        return f"Services({', '.join(r.name for _, r in self._entries)})"

    def __bool__(self) -> bool:
        return bool(self._entries)

    def identify(self, authorization: str | None) -> Caller | None:
        """The service whose credential this bearer is, else `None`. Every recogniser is compared
        in constant time, so how long it takes says nothing of which one, if any, matched."""
        if not authorization or not authorization.startswith("Bearer "):
            return None
        credential = authorization[len("Bearer "):]
        if not _CREDENTIAL_RE.fullmatch(credential):
            return None
        presented = _digest(credential)
        found: ServiceRegistration | None = None
        for digest, registration in self._entries:
            if hmac.compare_digest(presented, digest):
                found = registration
        return None if found is None else Caller(kind=CallerKind.SERVICE, service=found)

    def check_served(self, operations: Sequence[OperationRoute]) -> None:
        """Refuse a registered kind that no given operation route serves."""
        served = {f"{o.contract.value}.{spec.kind}" for o in operations for spec in o.kinds}
        for _, registration in self._entries:
            if unserved := sorted(registration.kinds - served):
                raise ValueError(f"service {registration.name!r} names kind {unserved[0]!r}, "
                                 "which the private door does not serve")


@web.middleware
async def service_reach(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
) -> web.StreamResponse:
    """A service reaches only the contracts it is registered for, reads included."""
    caller: Caller | None = request.get(CALLER_KEY)
    if caller is not None and caller.service is not None:
        parts = request.path.split("/")
        if (len(parts) > 2 and parts[1] == "v1" and parts[2] in CONTRACT_NAMES
                and not caller.service.reaches(ContractName(parts[2]))):
            return not_found()
    return await handler(request)
