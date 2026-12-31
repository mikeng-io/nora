"""One live call at the call host: it joins the person's page, a speech model and the live pass in
the main process, and decides nothing of what is said. It passes sound on no further than her words
were read, tells the model what the pass finds out between two turns, and ends the call when it is
quiet, long, or one of the three is gone."""

from __future__ import annotations

import asyncio
import base64
import binascii
import itertools
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol

from nora.calls.app.page_stream import (
    Asked,
    CameraOff,
    Ended,
    FaceInView,
    FromPage,
    HangUp,
    Heard,
    Line,
    Looked,
    Looking,
    NameFace,
    NameRefused,
    Opened,
    Picture,
    Quiet,
    Speaking,
    Stay,
    Stop,
    ThatsMe,
    ToPage,
)
from nora.calls.app.pass_stream import (
    CALL_REQUEST,
    DropLook,
    FaceNamed,
    FromHost,
    FromPass,
    HeardSoFar,
    LineEnded,
    LookAnswer,
    LookShown,
    LookUp,
    OwnFace,
    PassEnded,
    PeopleInView,
    PictureFaces,
    Read,
    Request,
    RequestState,
    Said,
    Seen,
    Spent,
    StopLine,
    Unseen,
)
from nora.calls.domain.her_line import SECOND, HerLine
from nora.calls.domain.recall import worth_asking
from nora.calls.domain.speech import (
    Interrupted,
    NoraSaid,
    NoraSound,
    PersonSaid,
    PersonSpeaking,
    SpeechLine,
    Tool,
    ToolAsked,
    ToolsDropped,
    TurnOver,
    Used,
)

log = logging.getLogger("nora.calls.host")

Reason = Literal["hung_up", "quiet", "too_long", "replaced", "stopped", "unavailable"]
_MEMORY = "graph_search"
_MEMORY_CHARS = 2500
_LINE_CHARS = 6000
_TICK = 0.5
#: After so long without a word or a sound the talk counts as resting, whatever the model said last.
_RESTS_AFTER = 3.0
#: Lines of hers stopped in one call before the call itself ends.
_STOPS = 2
#: Looks for one answer. With nothing found she goes on with other words, and the talk waits.
_LOOKS = 6

REQUEST_TOOL = Tool(
    name=CALL_REQUEST,
    description=(
        "Hand on what this call cannot do itself: to send, make, change or promise something, to "
        "remind somebody later, or to think or search at length. You see to it beside the call "
        "and are told the answer when it is ready. Call it when they ask for such a thing, and "
        "say that you will see to it only once this has answered `taken`."),
    parameters={
        "type": "object", "required": ["request"], "additionalProperties": False,
        "properties": {"request": {
            "type": "string",
            "description": "All of what they asked for, in the language they speak, so that it can "
                           "be done without the call: what, for whom, when and where, with names "
                           "and times as said."}}},
)


@dataclass(frozen=True, slots=True)
class Limits:
    """In seconds."""

    quiet: float = 30.0
    #: How long before a quiet call ends the page says so.
    notice: float = 10.0
    longest: float = 600.0
    #: How far her sound may run ahead of the words that were read, and how long it then waits.
    lead: float = 3.0
    late: float = 3.0
    #: How long after a line has sounded its page may still say how much of it was heard.
    unheard: float = 4.0
    #: How long a picture waits for its marks before she is given it plain.
    unmarked: float = 0.4


class PageLine(Protocol):
    def messages(self) -> AsyncIterator[FromPage | bytes]: ...
    async def say(self, message: ToPage) -> None: ...
    async def play(self, sound: bytes) -> None: ...


class PassLine(Protocol):
    def messages(self) -> AsyncIterator[FromPass]: ...
    async def tell(self, message: FromHost) -> None: ...


@dataclass(slots=True)
class _Theirs:
    id: str
    text: str = ""
    answered: bool = False


class HostCall:
    def __init__(
        self, *, page: PageLine, held: PassLine, speech: SpeechLine, limits: Limits,
        recalls: bool, knows_faces: bool,
        mark: Callable[[bytes, Sequence[FaceInView]], bytes] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        today: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._page, self._held, self._speech = page, held, speech
        self._limits, self._recalls, self._knows_faces = limits, recalls, knows_faces
        self._clock, self._sleep, self._mark = clock, sleep, mark
        self.used: Counter[str] = Counter()
        self._ids = itertools.count(1)
        self._her: HerLine | None = None
        self._lines: dict[str, HerLine] = {}  # hers, until it is known what was heard of them
        self._theirs: _Theirs | None = None
        self._muted = False
        self._stops = 0
        self._speaking = False
        self._looks: dict[str, ToolAsked] = {}
        self._requests: dict[str, ToolAsked | None] = {}
        self._recalling: str | None = None
        self._looked = 0
        self._asking = False  # her turn so far asked for something
        self._pictures = itertools.count(1)
        #: The picture that waits for its marks, and what gives one to her plain when they are late.
        self._unmarked: tuple[int, bytes, float] | None = None
        self._late: set[asyncio.Task[None]] = set()
        self._times_off = 0
        self._camera = False
        #: How long each marked picture waited for its marks, in seconds, and how many went plain.
        self.marked_after: list[float] = []
        self.plain = 0
        #: How long after the person fell silent each answer began to sound, and how long her voice
        #: was silent within a line because the rest of it came late, in seconds.
        self.answered_after: list[float] = []
        self.holes: list[float] = []
        #: How long after a whole line should have ended its page said that it had. A page waits 1.5
        #: seconds for more of a line first (playback.ts); the rest is the way to it and back.
        self.told_after: list[float] = []
        self._silent_since: float | None = None
        self._view: str | None = None
        self._memory: str | None = None
        self._answers: list[str] = []
        self._resting = True
        self._last = self._stir = self._began = clock()
        self._playing_until = 0.0
        #: What was said in this call she has heard, so her memory is asked for what was before it.
        self._before = today().isoformat(timespec="seconds")
        self._warned = False

    # ---- from open to end ---------------------------------------------------------------------

    async def run(self) -> Reason:
        """Carry the call until it ends, and say why it did."""
        await self._page.say(Opened())
        await self._speech.tell("(The call has connected.)", answer=True)
        self._resting = False
        ways = [asyncio.create_task(way) for way in (
            self._from_page(), self._from_pass(), self._from_speech(), self._watch())]
        reason: Reason = "unavailable"
        try:
            done, _ = await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
            for way in done:
                if (exc := way.exception()) is not None:
                    log.error("a call was lost: %s", type(exc).__name__)
                else:
                    reason = way.result()
        finally:
            for way in ways:
                way.cancel()
            for late in self._late:
                late.cancel()
            await asyncio.gather(*ways, *self._late, return_exceptions=True)
            await self._close_lines()
        await self._page.say(Ended(reason=reason))
        return reason

    async def _close_lines(self) -> None:
        now = self._clock()
        for line in tuple(self._lines.values()):
            over = line.whole and not line.cut and now >= line.ends_at()
            await self._settle(line, line.played * 1000 / SECOND if over else self._so_far(line))
        await self._settle_theirs()

    def _id(self, kind: str) -> str:
        return f"{kind}{next(self._ids)}"

    # ---- the page -----------------------------------------------------------------------------

    async def _from_page(self) -> Reason:
        async for told in self._page.messages():
            match told:
                case bytes():
                    await self._speech.hear(told)
                case Picture():
                    await self._pictured(told)
                case CameraOff():
                    self._times_off += 1
                    self._camera = False
                    self._view, self._unmarked = "(camera) The camera is off.", None
                    if self._knows_faces:
                        await self._held.tell(Unseen())
                    await self._between()
                case ThatsMe() if self._knows_faces:
                    self._last = self._clock()
                    await self._held.tell(OwnFace())
                case NameFace() if self._knows_faces:
                    self._last = self._clock()
                    await self._held.tell(FaceNamed(number=told.number, name=told.name))
                case Heard():
                    line = self._lines.get(told.line)
                    if line is not None and (line.cut or line.whole):
                        if not line.cut and line.first_played_at is not None:
                            self.told_after.append(self._clock() - line.ends_at())
                        await self._settle(line, told.ms)
                case Stay():
                    self._last = self._clock()
                case HangUp():
                    return "hung_up"
        return "hung_up"

    async def _pictured(self, picture: Picture) -> None:
        try:
            jpeg = base64.b64decode(picture.jpeg, validate=True)
        except (binascii.Error, ValueError):
            return
        self._camera = True
        if not self._knows_faces:
            await self._speech.see(jpeg)
            return
        number = next(self._pictures)
        await self._plain()  # the one before, when its marks have not come
        self._unmarked = number, jpeg, self._clock()
        late = asyncio.create_task(self._plain_when_late(number))
        self._late.add(late)
        late.add_done_callback(self._late.discard)
        await self._held.tell(Seen(number=number, jpeg=picture.jpeg))

    async def _plain_when_late(self, number: int) -> None:
        await self._sleep(self._limits.unmarked)
        if self._unmarked is not None and self._unmarked[0] == number:
            await self._plain()

    async def _plain(self) -> None:
        waits, self._unmarked = self._unmarked, None
        if waits is not None:
            self.plain += 1
            with suppress(ConnectionError):  # a line that is lost ends the call by itself
                await self._speech.see(waits[1])

    async def _faces(self, told: PictureFaces) -> None:
        """Mark the picture that these are the faces of, unless she was given it already."""
        await self._page.say(told.faces)
        waits = self._unmarked
        if waits is None or waits[0] != told.number:
            return
        self._unmarked = None
        jpeg, before = waits[1], self._times_off
        if told.faces.faces and self._mark is not None:
            try:
                jpeg = await asyncio.to_thread(self._mark, jpeg, told.faces.faces)
            except Exception as exc:  # noqa: BLE001 — a picture that cannot be drawn on goes plain
                log.warning("a picture could not be marked: %s", type(exc).__name__)
        if before == self._times_off:
            self.marked_after.append(self._clock() - waits[2])
            await self._speech.see(jpeg)

    # ---- the live pass ------------------------------------------------------------------------

    async def _from_pass(self) -> Reason:
        async for told in self._held.messages():
            match told:
                case Read():
                    if (line := self._lines.get(told.line)) is not None:
                        line.was_read()
                        if not line.cut:
                            await self._show(line)
                            await self._let_play(line)
                case StopLine():
                    if (line := self._lines.get(told.line)) is not None and not line.cut:
                        await self._stop(line)
                        if self._stops >= _STOPS:
                            return "stopped"
                case LookShown() if told.id != self._recalling:
                    await self._page.say(Looking(id=told.id, words=told.words))
                case LookAnswer():
                    await self._look_answered(told)
                case RequestState():
                    await self._request_stands(told)
                case PeopleInView():
                    self._view = told.said
                    await self._page.say(told.view)
                    await self._between()
                case PictureFaces():
                    await self._faces(told)
                case NameRefused():
                    await self._page.say(told)
                case PassEnded():
                    return told.reason
        return "unavailable"

    async def _look_answered(self, told: LookAnswer) -> None:
        if told.id == self._recalling:
            self._recalling = None
            if told.outcome == "found":
                self._memory = f"(from memory) {told.said[:_MEMORY_CHARS]}"
                await self._between()
            return
        if (asked := self._looks.pop(told.id, None)) is not None:
            await self._page.say(Looked(id=told.id, outcome=told.outcome, words=told.words))
            await self._speech.give(asked, told.said)

    async def _request_stands(self, told: RequestState) -> None:
        if told.id not in self._requests:
            return
        await self._page.say(Asked(id=told.id, state=told.state))
        asked, self._requests[told.id] = self._requests[told.id], None
        if told.state == "waiting":
            if asked is not None:
                await self._speech.give(asked, '{"status": "taken"}')
            return
        del self._requests[told.id]
        if told.state == "failed" and asked is not None:
            await self._speech.give(asked, '{"status": "unavailable", "note": "It was not '
                                    'recorded. Say so, and that they can write it to you."}')
            return
        self._answers.append(
            f"(answer) {told.text}" if told.text else
            "(answer) What they asked for could not be done now. They can write it to you.")
        await self._between()

    # ---- the speech model ---------------------------------------------------------------------

    async def _from_speech(self) -> Reason:
        async for event in self._speech.events():
            self._stir = self._clock()
            match event:
                case PersonSpeaking():
                    await self._spoke(event.on)
                case PersonSaid():
                    await self._they_said(event.words)
                case NoraSaid() if not self._muted:
                    await self._she_said(event.words)
                case NoraSound() if not self._muted:
                    line = await self._hers()
                    line.sound(event.sound)
                    await self._let_play(line)
                case Interrupted():
                    if self._her is not None:
                        await self._break_off(self._her)
                case ToolAsked():
                    await self._asked(event)
                case ToolsDropped():
                    await self._dropped(event)
                case TurnOver():
                    await self._turn_over()
                case Used():
                    self.used.update(event.units)
                    if event.units:
                        await self._held.tell(Spent(
                            input_tokens=_ways(event.units, "in_"),
                            output_tokens=_ways(event.units, "out_")))
        return "unavailable"

    async def _spoke(self, on: bool) -> None:
        self._speaking, self._resting = on, False
        self._silent_since = None if on else self._clock()
        if on and self._theirs is not None and self._theirs.answered:
            await self._settle_theirs()
        if on:  # the page falls silent by itself, so nothing more of what she says now is heard
            now = self._clock()
            for line in tuple(self._lines.values()):
                if not line.cut and (not line.whole or now < line.ends_at()):
                    self._muted = self._muted or not line.whole
                    await self._break_off(line)
        await self._page.say(Speaking(on=on))

    async def _they_said(self, words: str) -> None:
        self._resting = False
        if self._theirs is None:
            self._theirs = _Theirs(self._id("p"))
        self._theirs.text = (self._theirs.text + words)[:_LINE_CHARS]
        if self._theirs.text.strip():
            await self._held.tell(Said(
                line=self._theirs.id, by="person", text=self._theirs.text, camera=self._camera))
            await self._page.say(Line(
                id=self._theirs.id, by="person", text=self._theirs.text, state="open"))

    async def _hers(self) -> HerLine:
        """Her line now: a new one with her first word or sound of a turn."""
        self._resting = self._asking = False
        if self._theirs is not None:
            self._theirs.answered = True
        if self._her is None:
            self._her = HerLine(self._id("n"), self._limits.lead)
            self._lines[self._her.id] = self._her
            await self._show(self._her)
        return self._her

    async def _she_said(self, words: str) -> None:
        line = await self._hers()
        if (line.text + words).strip() and len(line.text) + len(words) <= _LINE_CHARS:
            line.say(words)
            await self._held.tell(Said(
                line=line.id, by="nora", text=line.text, camera=self._camera))

    async def _let_play(self, line: HerLine) -> None:
        now, goes_on = self._clock(), line.played > 0
        if sound := line.may_play(now):
            if goes_on and now > self._playing_until:
                self.holes.append(now - self._playing_until)
            if not goes_on and self._silent_since is not None:
                self.answered_after.append(now - self._silent_since)
                self._silent_since = None
            self._playing_until = max(self._playing_until, now) + len(sound) / SECOND
            await self._page.play(sound)

    async def _show(self, line: HerLine) -> None:
        await self._page.say(Line(id=line.id, by="nora", text=line.read, state="open"))

    async def _stop(self, line: HerLine) -> None:
        """What she says may not be heard on, so nothing more of this turn is."""
        self._stops += 1
        self._muted = not line.whole
        await self._break_off(line)

    async def _break_off(self, line: HerLine) -> None:
        line.stop()
        self._playing_until = self._clock()
        if self._her is line:
            self._her = None
        await self._page.say(Stop())

    async def _turn_over(self) -> None:
        self._muted = False
        if self._her is not None:
            self._her.whole = True
            self._her = None
        said = self._theirs.text if self._theirs is not None and self._theirs.answered else ""
        if said:
            await self._settle_theirs()
        asked, self._asking = self._asking, False
        if asked or self._looks:
            return  # she goes on with what she is given
        self._resting = True
        await self._between()
        # Her memory is asked about what was just said, also when she did not look.
        words = () if self._looked or not self._recalls else worth_asking(said)
        self._looked = 0
        if words and self._recalling is None:
            self._recalling = self._id("r")
            await self._held.tell(LookUp(
                id=self._recalling, name=_MEMORY, arguments={
                    "exact_terms": list(words), "until": self._before}))

    async def _asked(self, asked: ToolAsked) -> None:
        self._resting, self._asking = False, True
        if self._theirs is not None:
            self._theirs.answered = True
        if asked.name == CALL_REQUEST:
            text = str(asked.arguments.get("request") or "").strip()[:2000]
            if not text:
                await self._speech.give(asked, '{"status": "refused", "note": "Say what is '
                                        'asked for in request."}')
                return
            name = self._id("a")
            self._requests[name] = asked
            await self._held.tell(Request(id=name, text=text))
            return
        self._looked += 1
        if self._looked > _LOOKS:
            await self._speech.give(asked, '{"status": "refused", "note": "You looked long enough '
                                    'for one answer. Say what you found, or that you did not '
                                    'find it."}')
            return
        name = self._id("l")
        self._looks[name] = asked
        await self._held.tell(LookUp(
            id=name, name=asked.name[:64], arguments=dict(asked.arguments)))

    async def _dropped(self, dropped: ToolsDropped) -> None:
        for name in [n for n, asked in self._looks.items() if asked.id in dropped.ids]:
            del self._looks[name]
            await self._held.tell(DropLook(id=name))
            await self._page.say(Looked(id=name, outcome="unavailable", words=[]))

    async def _between(self) -> None:
        """Tell her what came up meanwhile: only while the talk rests, or it would cut her off."""
        if not self._resting or self._speaking or self._looks:
            return
        for told in (self._view, self._memory):
            if told is not None:
                await self._speech.tell(told, answer=False)
        self._view = self._memory = None
        if self._answers:
            self._resting = False
            await self._speech.tell(self._answers.pop(0), answer=True)

    # ---- the end of a line --------------------------------------------------------------------

    def _so_far(self, line: HerLine) -> float:
        """How many ms of a line were heard if it sounded on without a pause until now."""
        if line.first_played_at is None:
            return 0.0
        since = self._clock() - line.first_played_at
        return min(max(0.0, since), line.played / SECOND) * 1000

    async def _tell_heard(self, line: HerLine) -> None:
        """Should this host be lost, the main process knows what was heard of her line."""
        heard = line.heard(self._so_far(line)).strip()
        if len(heard) > line.told:
            line.told = len(heard)
            await self._held.tell(HeardSoFar(line=line.id, text=heard))

    async def _settle(self, line: HerLine, ms: float) -> None:
        if self._lines.pop(line.id, None) is None:
            return
        if self._her is line:
            self._her = None
        ms = min(ms, line.played * 1000 / SECOND)
        full = line.whole and not line.cut and ms >= 0.95 * line.played * 1000 / SECOND
        said = line.read if full else line.heard(ms)
        if line.text.strip():
            await self._held.tell(LineEnded(
                line=line.id, text=said, cut_off=not full, heard=ms > 0))
        await self._page.say(Line(
            id=line.id, by="nora", text=said, state="settled" if full else "cut_off"))

    async def _settle_theirs(self) -> None:
        line, self._theirs = self._theirs, None
        if line is not None and line.text.strip():
            await self._held.tell(LineEnded(line=line.id, text=None, cut_off=False, heard=True))
            await self._page.say(Line(id=line.id, by="person", text=line.text, state="settled"))

    # ---- time ---------------------------------------------------------------------------------

    async def _watch(self) -> Reason:
        while True:
            await self._sleep(_TICK)
            now = self._clock()
            if (ended := await self._time_passed(now)) is not None:
                return ended

    async def _time_passed(self, now: float) -> Reason | None:
        limits = self._limits
        if now - self._began >= limits.longest:
            return "too_long"
        for line in tuple(self._lines.values()):
            if line.waits_since is not None and now - line.waits_since > limits.late:
                log.warning("her words came too late to be read")
                await self._stop(line)
                if self._stops >= _STOPS:
                    return "stopped"
            elif line.cut and now - self._playing_until > limits.unheard:
                await self._settle(line, self._so_far(line))
            elif line.whole and now - line.ends_at() > limits.unheard:
                await self._settle(line, line.played * 1000 / SECOND)
            elif not line.cut:
                await self._tell_heard(line)
        busy = self._speaking or self._looks or self._requests or now < self._playing_until
        if busy or self._stir > self._last:
            self._last = max(self._last, now if busy else self._stir)
        elif not self._resting and now - self._stir > _RESTS_AFTER:
            self._resting = True
            await self._between()
        left = limits.quiet - (now - self._last)
        if left <= 0:
            return "quiet"
        if (soon := left <= limits.notice) or self._warned:
            self._warned = soon
            await self._page.say(Quiet(ends_in_seconds=round(left) if soon else None))
        return None


def _ways(units: Mapping[str, int], way: str) -> int | None:
    told = [count for kind, count in units.items() if kind.startswith(way)]
    return sum(told) if told else None
