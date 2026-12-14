"""Require a usable WhatsApp identity from the bridge self endpoint. One call, hard-fail: the bridge
answers phone and lid together or not at all, so a failed derivation is a startup error."""

from __future__ import annotations

import aiohttp

from nora.domain.whatsapp_jid import lid_form, phone_form

from ...domain.identity import Identifier
from ...infra.service_auth import service_auth_headers


class WhatsAppIdentityError(Exception):
    """`GET /self` failed (a non-200 — 503 while the socket is down — or an
    unreachable bridge) or returned a body with no usable phone."""


async def derive_identity(
    base_url: str,
    *,
    timeout: float = 5.0,  # noqa: ASYNC109 -- caller budget; asyncio.timeout is Phase 6
) -> tuple[str, frozenset[Identifier]]:
    """Keep the phone as primary and include the LID because Baileys can use it for group senders
    and replies to Nora."""
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
        session.get(
            f"{base_url.rstrip('/')}/self", headers=service_auth_headers(),
        ) as resp,
    ):
        if resp.status != 200:
            raise WhatsAppIdentityError(f"GET /self returned HTTP {resp.status}")
        body = await resp.json()

    phone = body.get("phone") if isinstance(body, dict) else None
    if not isinstance(phone, str) or not phone:
        raise WhatsAppIdentityError("GET /self returned no usable phone")

    identifiers = {Identifier("whatsapp", "phone", phone_form(phone))}
    lid = body.get("lid")
    if isinstance(lid, str) and lid:
        identifiers.add(Identifier("whatsapp", "lid", lid_form(lid)))
    return phone_form(phone), frozenset(identifiers)
