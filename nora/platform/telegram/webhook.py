"""Telegram calls Nora with each update, for an installation where nothing runs between messages.

Telegram keeps an update until it is answered with success, so there is no journal here: success
is answered only once the update is recorded, or was refused as the bridge refuses it when it
reads. The contract is docs/design/platform/telegram.md."""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Awaitable, Callable

from aiohttp import web

from nora.platform.bridge.envelope import Envelope
from nora.platform.bridge.intake import sendable
from nora.platform.telegram.bridge import TelegramBridge

log = logging.getLogger("nora.platform.telegram.webhook")

UPDATE_PATH, LIVE_PATH = "/telegram", "/live"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"  # noqa: S105 — a header's name
#: All that one update may take, below the time in which its process is stopped.
UPDATE_SECONDS = 30.0


class TelegramWebhook:
    """`admit` brings what policy admits up to date; `record` returns once the event is durable."""

    def __init__(
        self, bridge: TelegramBridge, *, secret: str, admit: Callable[[], Awaitable[None]],
        record: Callable[[Envelope], Awaitable[object]],
    ) -> None:
        self._bridge, self._secret = bridge, secret.encode()
        self._admit, self._record = admit, record

    def routes(self) -> web.Application:
        app = web.Application()
        app.router.add_get(LIVE_PATH, self._live)
        app.router.add_post(UPDATE_PATH, self._update)
        return app

    async def _live(self, _req: web.Request) -> web.Response:
        return web.json_response({"live": True})

    async def _update(self, req: web.Request) -> web.Response:
        # Before anything of the call is read: whoever does not know it learns nothing.
        told = req.headers.get(SECRET_HEADER, "").encode(errors="surrogateescape")
        if not hmac.compare_digest(told, self._secret):
            return web.Response(status=401)
        try:
            async with asyncio.timeout(UPDATE_SECONDS):
                update = await req.json()
                await self._admit()
                await self._bridge.handle(update, keep=self._keep)
        except Exception as exc:  # noqa: BLE001 — not recorded for all we know: Telegram asks again
            log.warning("telegram update not taken (%s)", type(exc).__name__)
            return web.Response(status=503)
        return web.Response()

    async def _keep(self, envelope: Envelope) -> None:
        if not sendable(envelope):
            # Refused each time it came, it would hold back every message behind it.
            log.error("telegram update dropped: it cannot be recorded")
            return
        await self._record(envelope)
