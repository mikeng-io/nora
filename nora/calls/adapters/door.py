"""The public door's part of a live call: who may start one, and the line it hands on to the call
host. The door hears nothing of it: what arrives on one side leaves on the other."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass

import aiohttp
from aiohttp import WSMsgType, web

from nora.calls.adapters.offers import CallOfferItem
from nora.calls.app.page_stream import FROM_PAGE, MAX_TEXT_BYTES, TO_PAGE, Ended
from nora.calls.app.pass_stream import OnBehalf
from nora.domain.api import Caller, CallerKind
from nora.web.v1 import LineRoute

log = logging.getLogger("nora.calls.door")

CALLS_PATH = "/v1/voice/calls"
_CONNECT_SECONDS = 5.0

MayWrite = Callable[[str], Awaitable[bool | None]]
"""`direct` on the primary unit for one person; None when it cannot be told."""


@dataclass(frozen=True)
class DoorCalls:
    """Live calls as the public door offers them. `offer` is None while they are off."""

    offer: CallOfferItem | None
    people: Collection[str]
    may_write: MayWrite
    session: aiohttp.ClientSession
    host_url: str = ""
    credential: str = ""

    async def may_call(self, person_id: str) -> bool | None:
        """Named by the installation, and allowed to write to her: a call says no more."""
        if self.offer is None or person_id not in self.people:
            return False
        return await self.may_write(person_id)

    def route(self) -> LineRoute:
        return LineRoute(
            stable_name="calls", path=CALLS_PATH, callers=frozenset({CallerKind.PERSON}),
            may_open=self._may_open, carry=self._carry,
            incoming=("from_page", FROM_PAGE), outgoing=("to_page", TO_PAGE),
            max_message_bytes=MAX_TEXT_BYTES,
            summary="Talk with Nora aloud over a WebSocket that is open while the call lasts.",
            description="Binary messages are sound, 16 bits a sample, one channel, the low "
                        "byte first: 16,000 samples a second to Nora and 24,000 from her. Text "
                        "messages are JSON, as `x-nora-messages` says for each direction. "
                        "Send nothing before `opened`. A second call of the same person ends "
                        "the first.",
            not_offered="Calls are not offered to this person.")

    async def _may_open(self, caller: Caller) -> bool | None:
        # Only the person starts a call, by a press: no client they let in talks as them.
        if caller.person_id is None or caller.client_sign_in_id is not None:
            return False
        return await self.may_call(caller.person_id)

    async def _carry(self, caller: Caller, page: web.WebSocketResponse) -> None:
        if caller.person_id is not None:
            await self.carry(caller.person_id, page)

    async def carry(self, person_id: str, page: web.WebSocketResponse) -> None:
        """Join the page's line to one at the call host until either ends."""
        try:
            async with self.session.ws_connect(
                self.host_url.rstrip("/") + CALLS_PATH, heartbeat=15.0, compress=0,
                max_msg_size=MAX_TEXT_BYTES,
                timeout=aiohttp.ClientWSTimeout(ws_close=_CONNECT_SECONDS),
                headers={"Authorization": f"Bearer {self.credential}"},
            ) as host:
                await host.send_str(OnBehalf(person=person_id).model_dump_json())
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
