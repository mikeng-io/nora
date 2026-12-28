"""The call host's own door: the public door opens one line here for each call. The host opens one
to the main process and one to the speech model, and carries the call until any of them ends."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import suppress
from typing import Any

import aiohttp
from aiohttp import WSCloseCode, WSMsgType, web
from pydantic import TypeAdapter, ValidationError

from nora.calls.adapters.door import CALLS_PATH
from nora.calls.adapters.marking import marked
from nora.calls.app.host_call import REQUEST_TOOL, HostCall, Limits
from nora.calls.app.page_stream import (
    FROM_PAGE,
    MAX_SOUND_BYTES,
    MAX_TEXT_BYTES,
    TO_PAGE,
    Ended,
    FromPage,
    Stop,
    ToPage,
)
from nora.calls.app.pass_stream import (
    FROM_PASS,
    MAX_PASS_BYTES,
    PASSES_PATH,
    FromHost,
    FromPass,
    OnBehalf,
    Open,
    PassOpened,
)
from nora.calls.domain.her_line import SECOND
from nora.calls.domain.speech import SpeechModel, SpeechUnavailableError, Tool
from nora.domain.api import Caller, CallerKind
from nora.web.v1 import LineRoute

log = logging.getLogger("nora.calls.host")

FROM_DOOR: TypeAdapter[Any] = TypeAdapter(OnBehalf | FromPage)
_FIRST_WORD_SECONDS = 10.0
#: How long the main process may take to build what a call begins with.
_OPEN_SECONDS = 40.0
_MEMORY = "graph_search"
#: Two seconds of her sound: a message of the line holds no more than `MAX_TEXT_BYTES`.
_SOUND_BYTES = 2 * SECOND


class CallHost:
    def __init__(
        self, *, session: aiohttp.ClientSession, nora_url: str, credential: str,
        model: SpeechModel, limits: Limits, counted: Callable[..., None],
        most: int = 4,
    ) -> None:
        self._session, self._url = session, nora_url.rstrip("/") + PASSES_PATH
        self._credential, self._model, self._limits = credential, model, limits
        self._counted = counted
        self._free = asyncio.Semaphore(most)

    def route(self) -> LineRoute:
        async def may_open(_caller: Caller) -> bool:
            return True

        return LineRoute(
            stable_name="calls", path=CALLS_PATH, callers=frozenset({CallerKind.SERVICE}),
            may_open=may_open, carry=self._carry,
            incoming=("from_door", FROM_DOOR), outgoing=("to_page", TO_PAGE),
            max_message_bytes=MAX_TEXT_BYTES,
            summary="Carry one person's live call over a WebSocket.",
            description="As the public door's `calls`, which passes the page's messages on. The "
                        "first message is the door's own `on_behalf`, which says whose call it is.",
            not_offered="There are no live calls here.")

    async def _carry(self, _caller: Caller, line: web.WebSocketResponse) -> None:
        try:
            async with asyncio.timeout(_FIRST_WORD_SECONDS):
                first = OnBehalf.model_validate_json(await line.receive_str())
        except (TimeoutError, TypeError, ValidationError):
            return
        page = _Page(line)
        if self._free.locked():
            await page.say(Ended(reason="unavailable"))
            return
        async with self._free:
            try:
                await self._call(first.person, page)
            except (SpeechUnavailableError, aiohttp.ClientError, TimeoutError, OSError,
                    ValidationError, _NoCall) as exc:
                log.error("a call could not be carried: %s", type(exc).__name__)
                self._counted("unavailable", 0.0, {})
                await page.say(Ended(reason="unavailable"))

    async def _call(self, person: str, page: _Page) -> None:
        async with self._session.ws_connect(
            self._url, heartbeat=15.0, compress=0, max_msg_size=MAX_PASS_BYTES,
            headers={"Authorization": f"Bearer {self._credential}"},
        ) as socket:
            held = _Pass(socket)
            await held.tell(Open(person=person))
            async with asyncio.timeout(_OPEN_SECONDS):
                opened = await held.first()
            tools = [*(Tool(look.name, look.description, look.parameters)
                       for look in opened.looks), REQUEST_TOOL]
            async with self._model.connect(opened.instructions, tools) as speech:
                call = HostCall(
                    page=page, held=held, speech=speech, limits=self._limits,
                    recalls=any(look.name == _MEMORY for look in opened.looks),
                    knows_faces=opened.knows_faces, mark=marked)
                began = asyncio.get_running_loop().time()
                reason = await call.run()
                lasted = asyncio.get_running_loop().time() - began
            self._counted(reason, lasted, call.used)
            log.info("a call ended after %d s: %s", round(lasted), reason)
            log.info("%d answers began %d ms after the person fell silent at the median and %d at "
                     "most; her voice had %d holes, %d ms at most", *_waits(call.answered_after),
                     len(call.holes), round(max(call.holes, default=0) * 1000))
            log.info("the page told the end of %d lines %d ms after it at the median and %d at "
                     "most", *_waits(call.told_after))
            if call.marked_after or call.plain:
                log.info("%d pictures waited %d ms for their marks at the median and %d at most; "
                         "%d went plain", *_waits(call.marked_after), call.plain)
            # Any other end is a call that was cut off.
            await socket.close(code=WSCloseCode.OK if reason != "unavailable"
                               else WSCloseCode.GOING_AWAY)


def _waits(seconds: Sequence[float]) -> tuple[int, int, int]:
    """How many there were, and the middle and the longest of them in ms."""
    waits = sorted(seconds) or [0.0]
    return len(seconds), round(waits[len(waits) // 2] * 1000), round(waits[-1] * 1000)


class _NoCall(Exception):  # noqa: N818 — an answer, not a fault
    """The main process opened none."""


class _Page:
    def __init__(self, line: web.WebSocketResponse) -> None:
        self._line = line
        self._playing = asyncio.Lock()
        self._stops = 0

    async def messages(self) -> AsyncIterator[FromPage | bytes]:
        async for message in self._line:
            if message.type is WSMsgType.BINARY:
                if 0 < len(message.data) <= MAX_SOUND_BYTES and len(message.data) % 2 == 0:
                    yield message.data
            elif message.type is WSMsgType.TEXT:
                try:
                    yield FROM_PAGE.validate_json(message.data)
                except ValidationError:
                    log.warning("the page said something that is no message")
            else:
                return

    async def say(self, message: ToPage) -> None:
        self._stops += isinstance(message, Stop)
        if not self._line.closed:
            with suppress(ConnectionError):  # a page that hung up is past telling
                await self._line.send_str(message.model_dump_json())

    async def play(self, sound: bytes) -> None:
        """In order, also where the page takes it slowly; what a stop overtook is not sent."""
        stops = self._stops
        async with self._playing:
            for start in range(0, len(sound), _SOUND_BYTES):
                if self._line.closed or stops != self._stops:
                    return
                with suppress(ConnectionError):
                    await self._line.send_bytes(sound[start:start + _SOUND_BYTES])


class _Pass:
    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        self._socket = socket

    async def first(self) -> PassOpened:
        async for told in self.messages():
            if isinstance(told, PassOpened):
                return told
            break
        raise _NoCall

    async def messages(self) -> AsyncIterator[FromPass]:
        async for message in self._socket:
            if message.type is not WSMsgType.TEXT:
                return
            yield FROM_PASS.validate_json(message.data)

    async def tell(self, message: FromHost) -> None:
        if not self._socket.closed:
            await self._socket.send_str(message.model_dump_json())
