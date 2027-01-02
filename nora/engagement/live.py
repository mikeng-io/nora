"""The live pass: one engagement pass held open for as long as a person's call lasts
(docs/design/voice/live-call.md). It gives the call its context once, runs its looks, reads her
words as they come and records what both said. A speech model does the talking elsewhere; nothing
here hears a sound. Everything of one call runs in one context, so its looks and its deed belong to
the same pass."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, TypeVar
from zoneinfo import ZoneInfo

from nora.agent.egress import LeakGuard, scan_reply
from nora.agent.live_looks import LiveLooks, Look, unmade
from nora.agent.prefill import engagement_floor
from nora.agent.room import Room
from nora.domain import audience as audience_names
from nora.domain.framing import LIVE_HEADER
from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage, TagContext
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.domain.room_hold import RoomHolds
from nora.domain.spoken import call_hold
from nora.domain.values import now_utc
from nora.engagement.portal_records import PortalRoomRecords
from nora.engagement.slots import RoomHold
from nora.memory import record_pass_failure, seed_pass_shown, settle_pass
from nora.obs.tracing import TRACE_KIND, annotate, span

log = logging.getLogger("nora.engagement.live")
T = TypeVar("T")

By = Literal["person", "nora"]
#: The whole of one line. A turn of talk longer than this is not talk.
MAX_LINE_CHARS = 6000
#: How long a look may keep the talk waiting.
LOOK_SECONDS = 8.0
#: A question's budget of each tool is given this often in one call.
CALLS_EACH = 25
#: How long one write of a line may take before the call counts as one that cannot be recorded.
RECORD_SECONDS = 15.0
_BEGINS = "(calls you)"


class CallRefused(Exception):  # noqa: N818 — an answer, not a fault
    """No call: `denied`, or `unavailable` where that could not be told or built."""

    def __init__(self, reason: Literal["denied", "unavailable"]) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Opening:
    """What the speech model begins with."""

    call: str
    instructions: str
    looks: tuple[Mapping[str, Any], ...]


class SpokenLines(Protocol):
    """The record of a call's lines (`nora.infra.sql.spoken_lines`)."""

    async def write_line(self, person_id: str, unit: str, pass_id: str, ordinal: int, by: By,
                         text: str, camera: bool | None) -> int: ...

    async def heard_line(self, row_id: int, text: str) -> None: ...

    async def close_line(self, row_id: int, *, text: str | None, cut_off: bool,
                         heard: bool, camera: bool | None) -> None: ...


@dataclass(slots=True)
class _Line:
    by: By
    text: str
    #: Its row, once its beginning is written.
    row_id: int = 0
    #: What is known to have been heard of one of hers.
    heard: str = ""
    #: Whether the camera was on at some moment while it was said; None where nobody told.
    camera: bool | None = None


class LiveCall:
    """One open call. Its methods may be called from any task; each runs in the pass's context.
    Lines are written beside the talk, one after another: her sound is held until her words were
    read, so a talk that waited for a slow disk would have holes in her voice."""

    def __init__(
        self, *, person_id: str, unit: str, pass_id: str, lines: SpokenLines, hold: RoomHold,
        guard: Callable[[str], str | None], metrics: Any, record_seconds: float = RECORD_SECONDS,
    ) -> None:
        self.person_id, self.unit, self.pass_id = person_id, unit, pass_id
        self.hold = hold
        self.ended = asyncio.Event()
        #: Why it ended, where it was not its host that ended it.
        self.replaced = False
        #: The row of the person's newest line: what a call request answers.
        self.asked_in: int | None = None
        self.spoken_to = asyncio.Event()
        self._lines, self._guard, self._metrics = lines, guard, metrics
        self._context = contextvars.copy_context()
        self._scope = ExitStack()
        self._looks: LiveLooks | None = None
        self._open: dict[int, _Line] = {}
        self._ordinal = 0
        self._record_seconds = record_seconds
        #: The newest write of the record. Each waits for the one before it.
        self._written: asyncio.Task[None] | None = None
        self._unrecorded = asyncio.Event()
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    # ---- the pass's own context ---------------------------------------------------------------

    def enter(self, manager: Any) -> Any:
        """Enter a context manager for the rest of the call, in the call's context."""
        return self._context.run(self._scope.enter_context, manager)

    def enter_here(self, manager: Any) -> Any:
        """The same from inside the call's context."""
        return self._scope.enter_context(manager)

    async def within(self, work: Coroutine[Any, Any, T]) -> T:
        """Run `work` as part of this pass."""
        return await asyncio.create_task(work, context=self._context)

    def give(self, looks: LiveLooks) -> None:
        self._looks = looks

    # ---- looking ------------------------------------------------------------------------------

    async def look(self, look_id: str, name: str, arguments: Mapping[str, Any]) -> Look:
        if self._looks is None or self.ended.is_set() or look_id in self._tasks:
            return unmade()
        task = asyncio.create_task(
            self._looks.make(look_id, name, arguments), context=self._context)
        self._tasks[look_id] = task
        try:
            made = await task
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if caller is not None and caller.cancelling():
                task.cancel()
                raise
            made = unmade()  # the model took the question back
        finally:
            self._tasks.pop(look_id, None)
        self._metrics.inc("nora_live_looks_total", outcome=made.outcome)
        return made

    def drop_look(self, look_id: str) -> None:
        if (task := self._tasks.get(look_id)) is not None:
            task.cancel()

    # ---- speaking -----------------------------------------------------------------------------

    def refuses(self, text: str) -> str | None:
        """Why these words of hers may not be heard, or None."""
        return self._guard(text)

    def begin_line(
        self, by: By, text: str, *, camera: bool | None = None,
    ) -> tuple[int, str | None]:
        """Begin a line with its first words. One of hers that may not be said is not written: its
        number and the reason come back, and the sound stops."""
        text = text[:MAX_LINE_CHARS]
        self._ordinal += 1
        ordinal = self._ordinal
        if self.ended.is_set():
            return ordinal, "closed"
        if by == "nora" and (refused := self.refuses(text)) is not None:
            self._stopped(refused)
            return ordinal, refused
        line = self._open[ordinal] = _Line(by, text, camera=camera)

        async def write() -> None:
            line.row_id = await self._lines.write_line(
                self.person_id, self.unit, self.pass_id, ordinal, by, text, camera)
            if by == "person":
                self.asked_in = line.row_id

        self._record(write)
        if by == "person":
            self.spoken_to.set()
        return ordinal, None

    def hear(self, ordinal: int, text: str, *, camera: bool | None = None) -> str | None:
        """A line's words so far. For hers, why they may not go on."""
        line = self._open.get(ordinal)
        if line is None:
            return "closed"
        if line.by == "nora" and (refused := self.refuses(text)) is not None:
            self._stopped(refused)
            return refused  # the refused words are not kept: the line ends as it last was
        line.text = text[:MAX_LINE_CHARS]
        if camera is not None:
            line.camera = line.camera or camera
        return None

    def heard_so_far(self, ordinal: int, text: str) -> None:
        """What was heard until now of a line of hers. The record is told once, with the first of
        it, so that a line nobody ends is not taken for one nobody heard."""
        line = self._open.get(ordinal)
        if line is None or line.by != "nora" or not (text := text[:MAX_LINE_CHARS].strip()) \
                or self.refuses(text) is not None:
            return
        first, line.heard = not line.heard, text
        if first:
            self._record(lambda: self._lines.heard_line(line.row_id, text))

    def settle_line(self, ordinal: int, *, said: str | None, cut_off: bool,
                    heard: bool = True) -> None:
        """End a line with what was really `said`; None is the words it last had."""
        line = self._open.pop(ordinal, None)
        if line is None:
            return
        text = line.text if said is None else said[:MAX_LINE_CHARS]
        if line.by == "nora" and self.refuses(text) is not None:
            text = line.text
        self._record(lambda: self._lines.close_line(
            line.row_id, text=text.strip() or None, cut_off=cut_off,
            heard=heard and bool(text.strip()), camera=line.camera))

    def _stopped(self, reason: str) -> None:
        log.error("speech stopped: %s", reason)
        self._metrics.inc("nora_live_speech_stopped_total", reason=reason)

    # ---- the record ---------------------------------------------------------------------------

    def _record(self, write: Callable[[], Awaitable[None]]) -> None:
        """Write after all that came before; after one that failed nothing more is written."""
        before = self._written

        async def after() -> None:
            if before is not None:
                await before
            try:
                async with asyncio.timeout(self._record_seconds):
                    await write()
            except Exception:
                self._unrecorded.set()
                raise

        self._written = asyncio.create_task(after(), context=self._context)

    async def recorded(self) -> None:
        """Until all that was said so far is in the record. Raises what kept a line out of it."""
        if self._written is not None:
            await asyncio.shield(self._written)

    async def unrecorded(self) -> None:
        """Until a line could not be written, and then raises why."""
        await self._unrecorded.wait()
        await self.recorded()

    # ---- ending -------------------------------------------------------------------------------

    async def end(self, *, failed: str | None = None) -> None:
        """Close what is open as cut off, leave the deed with its one stimulus, let the hold go."""
        if self.ended.is_set():
            return
        self.ended.set()
        for task in tuple(self._tasks.values()):
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        for ordinal, line in tuple(self._open.items()):
            hers = line.by == "nora"
            self.settle_line(ordinal, said=line.heard if hers else None, cut_off=True,
                             heard=bool(line.heard) or not hers)
        try:
            await self.recorded()
        except Exception as exc:  # noqa: BLE001 — the deed closes what is still open
            log.error("a call's line was left open (%s)", type(exc).__name__)

        async def close() -> None:
            annotate(**{"nora.live.lines": self._ordinal, "nora.outcome": failed or "ended"})
            if failed is not None:
                await record_pass_failure(reason=failed)
            await settle_pass()

        try:
            await self.within(close())
        except Exception as exc:  # noqa: BLE001 — recovery publishes the deed later
            log.error("a call was not settled (%s)", type(exc).__name__)
        finally:
            self._context.run(self._scope.close)
            await self.hold.release()


class LivePasses:
    """Opens live passes: one at a time for each person, for whom `may_call` says."""

    def __init__(
        self, *, access: Any, policy: Any, assembler: Any, graph: Any, registry: Any,
        doctrine: Any, records: Any, portal_lines: Any, lines: SpokenLines, holds: RoomHolds | None,
        metrics: Any, canary: str, display_name: str, model: str, context_window: int,
        may_call: Callable[[str], Awaitable[bool | None]],
        zone: ZoneInfo, clock: Callable[[], datetime] = now_utc,
        look_seconds: float = LOOK_SECONDS,
    ) -> None:
        self._access, self._policy, self._assembler = access, policy, assembler
        self._graph, self._registry, self._doctrine = graph, registry, doctrine
        self._records, self._portal_lines, self._lines = records, portal_lines, lines
        self._holds, self._metrics, self._canary = holds, metrics, canary
        self._display_name, self._model = display_name, model
        self._context_window, self._may_call = context_window, may_call
        self._clock, self._zone = clock, zone
        self._look_seconds = look_seconds
        self._calls: dict[str, LiveCall] = {}
        self._opening = asyncio.Lock()

    def call(self, pass_id: str) -> LiveCall | None:
        """The open call of that name."""
        found = next((c for c in self._calls.values() if c.pass_id == pass_id), None)
        return None if found is None or found.ended.is_set() else found

    @property
    def calls(self) -> tuple[LiveCall, ...]:
        return tuple(self._calls.values())

    async def open(self, person: str) -> tuple[LiveCall, Opening]:
        """Open `person`'s call, ending one they have open. Raises `CallRefused`."""
        try:
            call, opening = await self._opened(*await self._admitted(person))
        except CallRefused as refused:
            self._metrics.inc("nora_live_calls_total", outcome=refused.reason)
            raise
        self._metrics.inc("nora_live_calls_total", outcome="opened")
        return call, opening

    async def _opened(self, person_id: str, unit: str) -> tuple[LiveCall, Opening]:
        async with self._opening:
            if (before := self._calls.get(person_id)) is not None:
                before.replaced = True
                await self.end(before)
            hold = RoomHold(call_hold(person_id), self._holds)
            if not await hold.take(None):
                raise CallRefused("unavailable")
            doctrine = self._doctrine.get(applies_to=audience_names.LIVE)
            leak = LeakGuard(doctrine, self._canary)
            call = LiveCall(
                person_id=person_id, unit=unit, pass_id=uuid.uuid4().hex, lines=self._lines,
                hold=hold, metrics=self._metrics,
                # Calls are off where content checks are on, so credentials and doctrine are read.
                guard=lambda text: leak.check(text) or scan_reply(text, content_checks=False))
            try:
                opening = await self._prepared(call, doctrine)
            except BaseException as exc:
                await call.end(failed="handler_error")
                if isinstance(exc, Exception):
                    log.error("a call could not be prepared (%s)", type(exc).__name__)
                    raise CallRefused("unavailable") from None
                raise
            self._calls[person_id] = call
        return call, opening

    async def end(self, call: LiveCall, *, failed: str | None = None) -> None:
        if self._calls.get(call.person_id) is call:
            del self._calls[call.person_id]
            self._metrics.inc("nora_live_calls_total", outcome=failed or "ended")
        await call.end(failed=failed)

    async def _admitted(self, person: str) -> tuple[str, str]:
        try:
            person_id = await self._access.canonical_person(person) or person
            room = self._policy.conversation(PORTAL, person_id)
            allowed = await self._may_call(person_id)
        except Exception as exc:  # noqa: BLE001 — never log whose
            log.error("a call could not be admitted (%s)", type(exc).__name__)
            raise CallRefused("unavailable") from None
        if allowed is False:
            raise CallRefused("denied")
        if allowed is None or room is None or not room.unit:
            raise CallRefused("unavailable")
        return person_id, room.unit

    async def _prepared(self, call: LiveCall, doctrine: Any) -> Opening:
        now = self._clock().astimezone(self._zone)
        message = NormalizedMessage(
            platform=PORTAL, conversation_id=call.person_id, conversation_type="dm",
            sender_id=call.person_id, sender_name=None, timestamp=int(now.timestamp() * 1000),
            body=_BEGINS, raw={}, message_id=call.pass_id, admitted_unit=call.unit)
        call.enter(span("engagement", **{
            TRACE_KIND: "generation", "nora.loop": "engagement", "nora.pass_kind": "live",
            "nora.tag_id": call.pass_id, "nora.platform": PORTAL}))
        return await call.within(self._assembled(call, doctrine, message, now))

    async def _assembled(
        self, call: LiveCall, doctrine: Any, message: NormalizedMessage, now: datetime,
    ) -> Opening:
        ctx: TagContext = await self._assembler.assemble(request=EngagementRequest(
            message=message, decision=EngageDecision(engage=True, reason="live_call"),
            tag_id=call.pass_id))
        if ctx.tagger is None:
            raise LookupError("the caller is nobody she knows")
        acts = self._records.delivery_acts
        call.enter_here(acts.pass_scope(ctx, "live", self._model, doctrine.sha256))
        room = Room(platform=PORTAL, conversation_id=call.person_id, roster_source=None,
                    access=self._access, tagger=ctx.tagger, self_ids=frozenset(),
                    trigger_message_ids=())
        registry = self._registry.for_talk()
        surface = registry.surface(
            live=True, engagement=True, conversation_id=call.person_id, conversation_type="dm",
            store=PortalRoomRecords(self._records, self._portal_lines, self._access,
                                    call.person_id),
            persons=self._access.persons_view(), deliverer=None, metrics=self._metrics, room=room,
            context_window=self._context_window, transcript=ctx.transcript, message=message)
        looks = LiveLooks(surface.tools, registry.budgets(), seconds=self._look_seconds,
                          calls_each=CALLS_EACH)
        call.give(looks)
        floor = engagement_floor(
            replace(ctx, computer=None, documents=None, subagents=None),
            display_name=self._display_name, tagger_name=ctx.tagger.name, now=now,
            context_window=self._context_window, catalogue="")
        prefill, last, shown = await self._graph.prompt(
            "live", ctx, floor=floor, unit=call.unit, display_name=self._display_name, now=now,
            header=LIVE_HEADER, room=room, show_nora_profile=False)
        seed_pass_shown(shown)
        context = "\n".join(part["text"] for turn in prefill if turn["role"] == "user"
                            for part in turn["content"])
        return Opening(call=call.pass_id, looks=tuple(looks.declared()),
                       instructions="\n\n".join((doctrine.text, context, last)))
