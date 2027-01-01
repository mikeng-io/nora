"""Linking WhatsApp, again or for the first time, for somebody who asks in the web app
(docs/design/platform/whatsapp.md).

The public door cannot reach a bridge. It records the request, and this loop of running Nora has
the bridge carry it out. The code goes from the bridge to the browser sealed to the browser's own
key: neither the door nor the database can read it, and nothing here logs it."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast, get_args

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from nora.app.bridge_endpoints import bridge_endpoint
from nora.app.connecting import linked_account
from nora.app.known_services import WHATSAPP
from nora.infra.sql.connections import ConnectionDesk
from nora.infra.sql.relinks import RelinkState, SqlRelinks
from nora.platform.bridge.client import BridgeAdapter, BridgeUnavailableError

log = logging.getLogger("nora.app.relink")

#: How long until it is looked at again, in seconds: while somebody waits, and while nobody does.
_BUSY_SECONDS, _IDLE_SECONDS = 1.5, 3.0
_NONCE_BYTES = 12


def seal(code: list[str], *, key: str, purpose: str) -> str:
    """`code` for the holder of `key` alone, a P-256 point in base64url: the point of a key made
    for this once, a nonce and AES-GCM. A key that is no point raises `ValueError`."""
    raw = urlsafe_b64decode(key + "=" * (-len(key) % 4))
    theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    ours = ec.generate_private_key(ec.SECP256R1())
    secret = HKDF(hashes.SHA256(), 32, salt=None, info=purpose.encode()).derive(
        ours.exchange(ec.ECDH(), theirs))
    nonce = os.urandom(_NONCE_BYTES)
    point = ours.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    closed = AESGCM(secret).encrypt(nonce, json.dumps(code).encode(), None)
    return urlsafe_b64encode(point + nonce + closed).decode().rstrip("=")


class LinkingBridge(Protocol):
    async def link_again(
        self, attempt_id: str, *, first: bool = False,
    ) -> tuple[str, list[str] | None]: ...

    async def resolve_identity(self) -> Any: ...

    async def close(self) -> None: ...


class Relinking:
    """Carries out one request at a time, for as long as its page asks about it."""

    def __init__(
        self, store: SqlRelinks, bridge: LinkingBridge, desk: ConnectionDesk, *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store, self._bridge, self._desk, self._sleep = store, bridge, desk, sleep

    async def run(self) -> None:
        try:
            while True:
                try:
                    busy = await self.once()
                except Exception as exc:  # noqa: BLE001 — the next request still has its turn
                    log.warning("linking again could not go on (%s)", type(exc).__name__)
                    busy = False
                await self._sleep(_BUSY_SECONDS if busy else _IDLE_SECONDS)
        finally:
            await self._bridge.close()

    async def once(self) -> bool:
        """Take the waiting request one step on. False when there is none."""
        asked = await self._store.next_relink()
        if asked is None:
            return False
        # Who asked may choose the first account. Whether there is none is only known now, and where
        # that can't be read this raises and the bridge is asked nothing.
        first = asked.first and not await self._desk.has_account(WHATSAPP)
        try:
            said, code = await self._bridge.link_again(str(asked.id), first=first)
            if said == "linked" and asked.first:
                # It is done once it is on record which account that was, so that none follows it.
                await self._desk.say_linked(
                    WHATSAPP, linked_account(await self._bridge.resolve_identity()))
        except BridgeUnavailableError:
            return True  # it starts again with the new session, or is asked again
        if said == "starting":
            return True
        if said not in get_args(RelinkState):
            said = "failed"
        sealed = None
        if said == "showing":
            if code is None:
                return True
            try:
                sealed = seal(code, key=asked.key, purpose=str(asked.id))
            except ValueError:
                said = "failed"
        await self._store.tell_relink(asked.id, cast("RelinkState", said), sealed)
        return True


def relinking(cfg: Any, engine: Any) -> Relinking | None:
    """The loop where WhatsApp is on, else None."""
    if not cfg.platforms.whatsapp.enabled:
        return None
    return Relinking(SqlRelinks(engine), BridgeAdapter(
        WHATSAPP, bridge_endpoint(cfg, WHATSAPP)), ConnectionDesk(engine))
