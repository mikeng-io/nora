"""The main process's end of a live call: one line per call, opened by the call host, over which the
live pass gives its context, makes its looks, reads her words and records what both said. When the
line is gone the pass ends, whichever side was lost."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from collections.abc import Callable, Coroutine
from contextlib import suppress
from typing import Any, Protocol

from aiohttp import WSCloseCode, WSMsgType, web
from pydantic import ValidationError

from nora.agent.live_looks import unmade
from nora.calls.adapters.requests import CallRequests
from nora.calls.app.page_stream import FaceInView, Faces, InView, NameRefused
from nora.calls.app.pass_stream import (
    FROM_HOST,
    FROM_PASS,
    MAX_HOST_BYTES,
    PASSES_PATH,
    DropLook,
    FaceNamed,
    FromPass,
    HeardSoFar,
    LineEnded,
    LookAnswer,
    LookOffered,
    LookShown,
    LookUp,
    Open,
    OwnFace,
    PassEnded,
    PassOpened,
    PeopleInView,
    PictureFaces,
    Read,
    Refused,
    Request,
    RequestState,
    Said,
    Seen,
    Spent,
    StopLine,
    Unseen,
)
from nora.config.live_call import CALL_HOST_LINE
from nora.domain.api import Caller, CallerKind
from nora.domain.in_view import PersonInView, PictureLookedAt, WhoIsInView
from nora.domain.room_hold import HoldLost
from nora.domain.usage import Measured
from nora.engagement.live import CallRefused, LiveCall, LivePasses, Opening
from nora.web.v1 import Carry, LineRoute, MayOpen

log = logging.getLogger("nora.calls.pass_line")

_FIRST_WORD_SECONDS = 10.0
_ASK_AGAIN_SECONDS = 1.0
_WORDS_SECONDS = 2.0
_WORDS, _WORD_CHARS = 6, 48
#: The arguments of her looks that hold words she looks for, and not a kind, a day or an id.
_SOUGHT = ("query", "exact_terms", "text", "words", "name", "place")


class Watching(Protocol):
    """Who the camera shows, for one call."""

    def see(self, picture: bytes, number: int) -> None: ...

    def off(self) -> None: ...

    def claim(self) -> None:
        """The caller says that the one unknown face in view is theirs."""
        ...

    async def name(self, number: int, name: str) -> bool:
        """The caller says who the face with this number is. False when a member is called so."""
        ...

    async def run(
        self, told: Callable[[WhoIsInView], Coroutine[Any, Any, None]],
        looked: Callable[[PictureLookedAt], Coroutine[Any, Any, None]],
    ) -> None:
        """Until cancelled, give the faces of each picture that was looked at, and who is there
        whenever that has changed."""
        ...


def passes_route(may_open: MayOpen, carry: Carry) -> LineRoute:
    return LineRoute(
        stable_name="live_passes", path=PASSES_PATH,
        callers=frozenset({CallerKind.SERVICE}), may_open=may_open, carry=carry,
        incoming=("from_host", FROM_HOST), outgoing=("from_pass", FROM_PASS),
        max_message_bytes=MAX_HOST_BYTES,
        summary="Hold one live pass open over a WebSocket for as long as a call lasts.",
        description="Text messages only, as `x-nora-messages` says for each direction. The "
                    "first is `open`. Closing the line ends the call, as cut off unless it is "
                    "closed as a normal end.",
        not_offered="There are no live calls here.")


def closed_route() -> LineRoute:
    """The line while calls are off: still declared, for the call host's registration names it,
    and opened for nobody."""
    async def may_open(_caller: Caller) -> bool:
        return False

    async def carry(_caller: Caller, _line: web.WebSocketResponse) -> None:
        return None

    return passes_route(may_open, carry)


class PassLines:
    """Holds one live pass for each open line. `watching` makes what recognises who is in view for
    a unit and its caller; None while nobody is recognised in a call. `model` is the one that
    speaks."""

    def __init__(self, passes: LivePasses, requests: CallRequests, *, model: str,
                 watching: Callable[[str, str], Watching] | None = None) -> None:
        self._passes, self._requests, self._watching = passes, requests, watching
        self._model = model

    def route(self) -> LineRoute:
        async def may_open(caller: Caller) -> bool:
            # A service that names no collections has all of its contract, but this one speaks for
            # people, so it must be named.
            service = caller.service
            return service is not None and CALL_HOST_LINE in (service.collections or ())

        return passes_route(may_open, self._carry)

    async def _carry(self, _caller: Caller, line: web.WebSocketResponse) -> None:
        try:
            async with asyncio.timeout(_FIRST_WORD_SECONDS):
                first = FROM_HOST.validate_json(await line.receive_str())
        except (TimeoutError, TypeError, ValidationError):
            return
        if not isinstance(first, Open):
            return
        try:
            call, opening = await self._passes.open(first.person)
        except CallRefused as refused:
            await line.send_str(Refused(reason=refused.reason).model_dump_json())
            return
        failed: str | None = "cut_off"
        usage = Measured("calling", self._model)
        talk = _Conversation(self, call, line)
        try:
            await call.hold.run(talk.run(
                opening, None if self._watching is None
                else self._watching(call.unit, call.person_id)))
            if line.close_code == WSCloseCode.OK or call.replaced:
                failed = None
        except HoldLost:
            log.warning("a call lost its hold")
        finally:
            usage.tell(input=talk.heard, output=talk.spoken)
            if failed is not None:
                usage.refused()
            usage.end()
            await asyncio.shield(self._passes.end(call, failed=failed))
            if not line.closed:
                await line.send_str(PassEnded(
                    reason="replaced" if call.replaced else "unavailable").model_dump_json())


class _Conversation:
    def __init__(self, owner: PassLines, call: LiveCall, line: web.WebSocketResponse) -> None:
        self._requests, self._call, self._line = owner._requests, call, line
        self._numbers: dict[str, int] = {}
        self._beside: set[asyncio.Task[None]] = set()
        self._watching: Watching | None = None
        #: The tokens her model says it took and gave; None until it says so.
        self.heard: int | None = None
        self.spoken: int | None = None

    async def run(self, opening: Opening, watching: Watching | None) -> None:
        self._watching = watching
        await self._tell(PassOpened(
            instructions=opening.instructions, knows_faces=watching is not None,
            looks=[LookOffered(name=look["name"], description=look["description"],
                               parameters=look["schema"]) for look in opening.looks]))
        if watching is not None:
            self._start(watching.run(self._in_view, self._looked_at),
                        _people(WhoIsInView(known=False)))
        ways = [asyncio.create_task(way) for way in (
            self._listen(), self._call.unrecorded(), self._call.ended.wait())]
        try:
            await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
            for way in ways:
                if way.done():
                    way.result()  # what could not be recorded ends the call
        finally:
            for task in (*ways, *self._beside):
                task.cancel()
            await asyncio.gather(*ways, *self._beside, return_exceptions=True)

    async def _listen(self) -> None:
        async for message in self._line:
            if message.type is not WSMsgType.TEXT:
                return
            await self._take(FROM_HOST.validate_json(message.data))

    async def _take(self, told: Any) -> None:
        match told:
            case Said():
                await self._said(told)
            case HeardSoFar():
                if (number := self._numbers.get(told.line)) is not None:
                    self._call.heard_so_far(number, told.text)
            case LineEnded():
                if (number := self._numbers.pop(told.line, None)) is not None:
                    self._call.settle_line(
                        number, said=told.text, cut_off=told.cut_off, heard=told.heard)
            case LookUp():
                self._start(self._look(told), LookAnswer(
                    id=told.id, outcome="unavailable", said=unmade().said, words=[]))
            case Spent():
                if told.input_tokens is not None:
                    self.heard = (self.heard or 0) + told.input_tokens
                if told.output_tokens is not None:
                    self.spoken = (self.spoken or 0) + told.output_tokens
            case DropLook():
                self._call.drop_look(told.id)
            case Request():
                self._start(self._request(told), RequestState(id=told.id, state="failed"))
            case Seen() if self._watching is not None:
                with_picture = _bytes(told.jpeg)
                if with_picture is not None:
                    self._watching.see(with_picture, told.number)
            case Unseen() if self._watching is not None:
                self._watching.off()
            case OwnFace() if self._watching is not None:
                self._watching.claim()
            case FaceNamed() if self._watching is not None:
                self._start(self._named(self._watching, told), NameRefused(reason="unavailable"))

    async def _said(self, told: Said) -> None:
        number = self._numbers.get(told.line)
        if number is None:
            self._numbers[told.line], refused = self._call.begin_line(
                told.by, told.text, camera=told.camera)
        else:
            refused = self._call.hear(number, told.text, camera=told.camera)
        if told.by == "nora":
            await self._tell(StopLine(line=told.line) if refused else Read(line=told.line))

    async def _look(self, asked: LookUp) -> None:
        await self._tell(LookShown(id=asked.id, words=self._shown(asked.arguments)))
        made = await self._call.look(asked.id, asked.name, asked.arguments)
        await self._tell(LookAnswer(id=asked.id, outcome=made.outcome, said=made.said, words=[]))

    def _shown(self, arguments: dict[str, Any]) -> list[str]:
        """Some of the words she looks for, as far as they may be said."""
        found: list[str] = []
        for value in map(arguments.get, _SOUGHT):
            found += [v for v in (value if isinstance(value, list) else [value])
                      if isinstance(v, str)]
        return [word for word in dict.fromkeys(w.strip() for w in found)
                if 1 < len(word) <= _WORD_CHARS and ":" not in word
                and self._call.refuses(word) is None][:_WORDS]

    async def _request(self, asked: Request) -> None:
        call = self._call
        with suppress(TimeoutError):  # her model may ask before their words have come
            await asyncio.wait_for(call.spoken_to.wait(), _WORDS_SECONDS)
        await call.recorded()  # the line it was asked in has its row
        if (row_id := call.asked_in) is None or call.refuses(asked.text) is not None:
            await self._tell(RequestState(id=asked.id, state="failed"))
            return
        tag = await self._requests.ask(person_id=call.person_id, unit=call.unit,
                                       pass_id=call.pass_id, row_id=row_id, text=asked.text)
        await self._tell(RequestState(id=asked.id, state="waiting"))
        while True:
            await asyncio.sleep(_ASK_AGAIN_SECONDS)
            state, text = await self._requests.answer(call.person_id, tag)
            if state != "waiting":
                await self._tell(RequestState(id=asked.id, state=state, text=text))
                return

    async def _named(self, watching: Watching, told: FaceNamed) -> None:
        if self._call.refuses(told.name) is not None:
            await self._tell(NameRefused(reason="unavailable"))
        elif not await watching.name(told.number, told.name):
            await self._tell(NameRefused(reason="member"))

    async def _in_view(self, who: WhoIsInView) -> None:
        await self._tell(_people(who))

    async def _looked_at(self, picture: PictureLookedAt) -> None:
        await self._tell(PictureFaces(number=picture.picture, faces=Faces(
            took_seconds=picture.took_seconds,
            faces=[FaceInView(
                number=face.number, name=face.name, by_caller=face.by_caller, box=face.box,
                joined=face.joined,
                pictures=face.pictures, steady=face.steady, likeness=face.likeness,
                score=face.score, turn=face.turn, sharpness=face.sharpness, size=face.size)
                for face in picture.faces])))

    def _start(self, work: Coroutine[Any, Any, None], lost: FromPass) -> None:
        """Do `work` beside the talk. Should it fail, `lost` is said, so nobody waits for it."""
        async def guarded() -> None:
            try:
                await work
            except Exception as exc:  # noqa: BLE001 — the talk goes on; its text may hold words
                log.error("something beside a call failed: %s", type(exc).__name__)
                with suppress(ConnectionError):
                    await self._tell(lost)

        task = asyncio.create_task(guarded())
        self._beside.add(task)
        task.add_done_callback(self._beside.discard)

    async def _tell(self, message: FromPass) -> None:
        if not self._line.closed:
            await self._line.send_str(message.model_dump_json())


def _bytes(picture: str) -> bytes | None:
    try:
        return base64.b64decode(picture, validate=True)
    except (binascii.Error, ValueError):
        return None


def _people(who: WhoIsInView) -> PeopleInView:
    names = [one.name for one in who.people if one.name is not None]
    return PeopleInView(said=_in_words(who), view=InView(
        status="ok" if who.known else "unavailable", names=names,
        others=len(who.people) - len(names), may_be_you=who.may_be_caller))


def _in_words(who: WhoIsInView) -> str:
    """The line the speech model is given; the doctrine of a call says how to take it."""
    if not who.known:
        return "(camera) You cannot tell who is in view now."
    left = f" {_listed(who.left)} left." if who.left else ""
    if not who.people:
        return f"(camera) Nobody is in view.{left}"
    if len(who.people) == 1 and who.may_be_caller:
        return ("(camera) In view: one person you do not know by face, so you cannot tell whether "
                f"it is the one you are talking with.{left}")
    order = ", from left to right" if len(who.people) > 1 else ""
    back = tuple(one.name for one in who.people if one.came_back and one.name)
    again = f" {_listed(back)} came back." if back else ""
    return f"(camera) In view{order}: {'; '.join(map(_person, who.people))}.{again}{left}"


def _person(one: PersonInView) -> str:
    """By the number the picture is marked with, for a name may be one that cannot be drawn."""
    if one.name is None:
        return "one person you do not know"
    said = "; the person you are talking with told you who it is" if one.by_caller else ""
    return f"{one.name} (marked {one.number}{said})"


def _listed(names: tuple[str, ...]) -> str:
    return " and ".join(names)
