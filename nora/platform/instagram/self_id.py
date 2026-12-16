"""Read identity through bridge health because no separate self endpoint exists. Require a usable
session because HTTP 200 can include a cached identity even during a checkpoint."""

from __future__ import annotations

import aiohttp

from ...domain.identity import Identifier
from ...infra.service_auth import service_auth_headers
from .ids import fbid_form, igid_form

# Only a usable session can send, react and receive. Checkpointed and logged-out sessions require
# intervention. Matched positively, so an unknown state fails closed as cannot act.
AUTHENTICATED = "authenticated"


class InstagramIdentityError(Exception):
    """Report unreadable identity or unusable sessions to the registry for recovery."""


async def derive_identity(
    base_url: str,
    *,
    timeout: float = 5.0,  # noqa: ASYNC109 -- caller budget; asyncio.timeout is Phase 6
) -> tuple[str, frozenset[Identifier]]:
    """Use the interop messaging ID as primary identity and supply typed aliases."""
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
        session.get(
            f"{base_url.rstrip('/')}/health", headers=service_auth_headers(),
        ) as resp,
    ):
        if resp.status != 200:
            raise InstagramIdentityError(f"GET /health returned HTTP {resp.status}")
        body = await resp.json()

    if not isinstance(body, dict):
        raise InstagramIdentityError("GET /health returned a body that is not an object")

    state = body.get("session")
    if state != AUTHENTICATED:
        detail = body.get("detail")
        suffix = f" ({detail})" if isinstance(detail, str) and detail else ""
        raise InstagramIdentityError(
            f"instagram session is {state!r}, not {AUTHENTICATED!r}{suffix} — "
            "a human has to clear it; the bridge cannot"
        )

    raw_self = body.get("self")
    self_block: dict = raw_self if isinstance(raw_self, dict) else {}
    fbid = fbid_form(self_block.get("fbid"))
    if not fbid:
        raise InstagramIdentityError("GET /health returned no usable self.fbid")

    identifiers = {Identifier("instagram", "fbid", fbid)}
    igid = igid_form(self_block.get("igid"))
    if igid:
        identifiers.add(Identifier("instagram", "igid", igid))
    return fbid, frozenset(identifiers)


async def read_username(
    base_url: str,
    *,
    timeout: float = 1.0,  # noqa: ASYNC109 -- caller budget, as derive_identity's
) -> str | None:
    """Read the live display username without promoting it to a matchable identity. None short
    of a 200 with a username; a checkpointed session's cached handle is still her handle."""
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
            session.get(
            f"{base_url.rstrip('/')}/health", headers=service_auth_headers(),
        ) as resp,
        ):
            if resp.status != 200:
                return None
            body = await resp.json()
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    raw_self = body.get("self")
    username = raw_self.get("username") if isinstance(raw_self, dict) else None
    if not isinstance(username, str) or not username.strip():
        return None
    return username.strip()
