"""The public door's part of a live call: who may start one, and the line it hands on to the call
host. The door hears nothing of it: what arrives on one side leaves on the other."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass

import aiohttp
from aiohttp import WSMsgType, web

from nora.voice.adapters.call_offers import CallOfferItem
from nora.voice.adapters.call_stream import FROM_PAGE, MAX_TEXT_BYTES, TO_PAGE, Ended
from nora.web.v1 import CallRoute

log = logging.getLogger("nora.voice.door_calls")

#: Names the caller to the call host, which believes it of this door alone.
PERSON_HEADER = "Nora-Person"
_CONNECT_SECONDS = 5.0

MayDirect = Callable[[str], Awaitable[bool | None]]
"""`direct` on the primary unit for one person; None when it cannot be told."""


@dataclass(frozen=True)
class DoorCalls:
    """Live calls as the public door offers them. `offer` is None while they are off."""

    offer: CallOfferItem | None
    people: Collection[str]
    may_direct: MayDirect
    session: aiohttp.ClientSession
    host_url: str = ""
    credential: str = ""

    async def may_call(self, person_id: str) -> bool | None:
        """Named by the installation, and allowed to write to her: a call says no more."""
        if self.offer is None or person_id not in self.people:
            return False
        return await self.may_direct(person_id)

    def route(self) -> CallRoute:
        return CallRoute(may_call=self.may_call, carry=self.carry, from_page=FROM_PAGE,
                         to_page=TO_PAGE, max_message_bytes=MAX_TEXT_BYTES)

    async def carry(self, person_id: str, page: web.WebSocketResponse) -> None:
        """Join the page's line to one at the call host until either ends."""
        try:
            async with self.session.ws_connect(
                self.host_url.rstrip("/") + "/v1/voice/calls", heartbeat=15.0, compress=0,
                max_msg_size=MAX_TEXT_BYTES,
                timeout=aiohttp.ClientWSTimeout(ws_close=_CONNECT_SECONDS),
                headers={"Authorization": f"Bearer {self.credential}", PERSON_HEADER: person_id},
            ) as host:
                await _join(page, host)
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            log.error("the call host could not be reached: %s", type(exc).__name__)
            if not page.closed:
                await page.send_str(Ended(reason="unavailable").model_dump_json())


async def _join(page: web.WebSocketResponse, host: aiohttp.ClientWebSocketResponse) -> None:
    ways = [asyncio.create_task(_pass_on(page, host)), asyncio.create_task(_pass_on(host, page))]
    try:
        await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for way in ways:
            way.cancel()
        await asyncio.gather(*ways, return_exceptions=True)


async def _pass_on(
    source: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
    target: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
) -> None:
    async for message in source:
        if message.type is WSMsgType.BINARY:
            await target.send_bytes(message.data)
        elif message.type is WSMsgType.TEXT:
            await target.send_str(message.data)
        else:
            return
