"""Live change streams: each tells one signed-in person THAT something they may see changed.

A change they may not see leaves no trace on their stream: visibility is decided before anything
enters it, keep-alives and checks keep their own fixed schedules, and only the loss of the
listener, which says nothing about whose change it was, closes every stream at once.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.changes import Change, ChangeAudience, ChangeKind, ChangeView

log = logging.getLogger("nora.web.v1.changes")

T = TypeVar("T")
KEEPALIVE = b":\n\n"
Write = Callable[[bytes], Awaitable[None]]
Reidentify = Callable[[], Awaitable[Caller | None] | Caller | None]
Views = Mapping[ContractName, ChangeView]


@dataclass(frozen=True)
class ChangeTimings:
    """Every interval and bound of a stream, in seconds and counts; none is hidden in the code."""

    keepalive: float
    decide: float
    check: float
    check_timeout: float
    life: float
    per_person: int
    total: int
    slow_bound: int
    pending_bound: int

    def __post_init__(self) -> None:
        if min(self.keepalive, self.decide, self.check, self.check_timeout, self.life) <= 0:
            raise ValueError("stream intervals are positive")
        if self.decide > self.check_timeout:
            raise ValueError("decisions come at least as often as a check may take")
        if self.check_timeout >= self.check:
            raise ValueError("a check must time out before the next one is due")
        if not 0 < self.per_person < self.total or min(self.slow_bound, self.pending_bound) < 1:
            raise ValueError("a person may hold fewer streams than the door, and bounds are >= 1")


class Clock(Protocol):
    """The time streams schedule by; tests inject one they move by hand."""

    def time(self) -> float:
        """Seconds on a monotonic scale."""
        ...

    async def sleep_until(self, when: float) -> None:
        """Return once `time()` has reached `when`."""
        ...


class LoopClock:
    """The running loop's monotonic time."""

    def time(self) -> float:
        return asyncio.get_running_loop().time()

    async def sleep_until(self, when: float) -> None:
        await asyncio.sleep(max(0.0, when - self.time()))


def notice_frame(contract: ContractName, collection: str) -> bytes:
    """One server-sent event: the contract, the collection and the kind, and nothing else."""
    body = {"contract": contract.value, "collection": collection,
            "kind": ChangeKind.CONTENT_CHANGED.value}
    return b"data: " + json.dumps(body, separators=(",", ":")).encode() + b"\n\n"


def _detached(coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
    """Run outside the request's context, so its span gains nothing per notice or check."""
    return asyncio.get_running_loop().create_task(coro, context=contextvars.Context())


@dataclass(eq=False)
class ChangeStream:
    """One open stream. Each `decide` interval, what is pending is asked about on its own, one
    question per contract and never after an earlier one, so a change is decided by the check of
    its own grid point and nothing hidden before it can move it."""

    # Pending and held changes are the distinct ones since the last grid point or fixed check;
    # past `pending_bound`, every stream's notices count as missed, which names nobody's change.
    hub: ChangeHub
    person_id: str
    session_id: str | None
    reidentify: Reidentify = field(repr=False)
    _pending: set[Change] = field(default_factory=set, repr=False)
    _held: set[Change] = field(default_factory=set, repr=False)
    _spawned: set[asyncio.Future[Any]] = field(default_factory=set, repr=False)
    started: bool = False
    _out: set[tuple[ContractName, str]] = field(default_factory=set, repr=False)
    _undelivered: int = 0
    _ready: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    ended: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def offer(self, change: Change) -> bool:
        """Take a published change for filtering; never waits. False when past the bound."""
        if self._done.is_set() or change in self._pending:
            return True
        if len(self._pending) + len(self._held) >= self.hub.timings.pending_bound:
            return False
        self._pending.add(change)
        return True

    def close(self) -> None:
        """End the stream; its handler returns and the client reconnects and reads again."""
        self._done.set()

    async def run(self, write: Write) -> None:
        """Serve until closed, then stop every task the stream started; a closed one returns."""
        try:
            if self._done.is_set():
                return
            self.started = True
            clock, timings = self.hub.clock, self.hub.timings
            start = clock.time()
            for body in (
                self._keepalive(write, start), self._checks(start), self._decide(start),
                self._sender(write), self._expire(start + timings.life),
            ):
                self._keep(_detached(self._guard(body)))
            await self._done.wait()
        finally:
            self.close()
            while self._spawned:  # what is awaited leaves here, never by a callback still queued
                spawned = tuple(self._spawned)
                self._spawned.difference_update(spawned)
                for future in spawned:
                    future.cancel()
                await asyncio.gather(*spawned, return_exceptions=True)
            self.hub.release(self)

    def _keep(self, future: asyncio.Future[T]) -> asyncio.Future[T]:
        """Track work the stream started, so ending the stream awaits all of it."""
        self._spawned.add(future)
        future.add_done_callback(self._spawned.discard)
        return future

    async def _guard(self, body: Coroutine[Any, Any, None]) -> None:
        try:
            await body
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a failed write or check ends the stream
            log.info("change stream ended: %s", type(exc).__name__)
        finally:
            self.close()

    async def _send(self, write: Write, frame: bytes) -> None:
        async with self._lock:
            await write(frame)

    async def _keepalive(self, write: Write, start: float) -> None:
        interval = self.hub.timings.keepalive
        beat = 1
        while True:
            await self.hub.clock.sleep_until(start + beat * interval)
            beat += 1
            await self._send(write, KEEPALIVE)

    async def _expire(self, at: float) -> None:
        await self.hub.clock.sleep_until(at)

    async def _checks(self, start: float) -> None:
        timings = self.hub.timings
        turn = 1
        while True:
            due = start + turn * timings.check
            await self.hub.clock.sleep_until(due)
            turn += 1
            views = await self._within(due + timings.check_timeout, self._session_and_views())
            if views is None:
                return
            held, self._held = self._held, set()
            await self._release(views, held)

    async def _decide(self, start: float) -> None:
        timings = self.hub.timings
        tick = 1
        while True:
            at = start + tick * timings.decide
            await self.hub.clock.sleep_until(at)
            tick += 1
            batch, self._pending = self._pending, set()
            for contract in {change.contract for change in batch}:
                part = {change for change in batch if change.contract is contract}
                self._keep(_detached(self._decide_part(contract, part, at + timings.check_timeout)))

    async def _decide_part(self, contract: ContractName, part: set[Change], by: float) -> None:
        """Release what `part` may show, or hold it for the next fixed check if unanswered."""
        try:
            views = await self._within(by, self._views((contract,)))
            if views is not None:
                await self._release(views, part)
                return
        except Exception as exc:  # noqa: BLE001 — never let one change end the stream
            log.info("change decision failed: %s", type(exc).__name__)
        self._held |= part

    async def _release(self, views: Views, batch: set[Change]) -> None:
        visible = [c for c in batch if c.contract in views and views[c.contract].sees(c)]
        if not visible:
            return
        deadline = self.hub.clock.time() + self.hub.timings.check_timeout
        if not await self._within(deadline, self._session_holds()):
            self.close()
            return
        self._out.update((c.contract, name) for c in visible for name in c.collections)
        self._undelivered += len(visible)
        if self._undelivered > self.hub.timings.slow_bound:
            self.close()
            return
        self._ready.set()

    async def _sender(self, write: Write) -> None:
        while True:
            await self._ready.wait()
            self._ready.clear()
            frames, self._out, self._undelivered = sorted(self._out), set(), 0
            await self._send(write, b"".join(notice_frame(c, name) for c, name in frames))

    async def _within(self, deadline: float, work: Awaitable[T]) -> T | None:
        """`work`'s answer, or None when it fails or is not answered by `deadline`."""
        # What is cancelled here is awaited when the stream ends, so it cannot move a deadline.
        job = self._keep(asyncio.ensure_future(work))
        timer = self._keep(asyncio.ensure_future(self.hub.clock.sleep_until(deadline)))
        racing: set[asyncio.Future[Any]] = {job, timer}
        try:
            await asyncio.wait(racing, return_when=asyncio.FIRST_COMPLETED)
            if not job.done() or job.cancelled() or job.exception() is not None:
                return None
            return job.result()
        finally:
            job.cancel()
            timer.cancel()

    async def _session_holds(self) -> bool:
        answer = self.reidentify()
        caller = await answer if inspect.isawaitable(answer) else answer
        return (isinstance(caller, Caller) and caller.kind is CallerKind.PERSON
                and caller.person_id == self.person_id and caller.session_id == self.session_id)

    async def _views(self, contracts: Iterable[ContractName]) -> Views | None:
        """Each contract's view, None if any is unanswered; a contract with no rule shows none."""
        views: dict[ContractName, ChangeView] = {}
        for contract in set(contracts):
            audience = self.hub.audiences.get(contract)
            if audience is None:
                continue
            view = await audience.reach(self.person_id)
            if view is None:
                return None
            views[contract] = view
        return views

    async def _session_and_views(self) -> Views | None:
        if not await self._session_holds():
            return None
        return await self._views(self.hub.audiences)


class ChangeHub:
    """Every open stream of one door, fed by the listener. Satisfies `ChangeReceiver`."""

    def __init__(
        self,
        audiences: Mapping[ContractName, ChangeAudience],
        timings: ChangeTimings,
        clock: Clock | None = None,
    ) -> None:
        self.audiences = dict(audiences)
        self.timings = timings
        self.clock: Clock = clock if clock is not None else LoopClock()
        self._streams: set[ChangeStream] = set()
        self._per_person: dict[str, int] = {}
        self._total = 0
        self._listening = False
        self._closing = False

    def received(self, change: Change) -> None:
        overflow = False
        for stream in tuple(self._streams):
            overflow |= not stream.offer(change)
        if overflow:
            self.missed()

    def missed(self) -> None:
        self._close_all()

    def listening(self, on: bool) -> None:
        self._listening = on
        if not on:
            self._close_all()

    def open(self, caller: Caller, reidentify: Reidentify) -> ChangeStream | None:
        """A new stream, or None while not listening or at a limit. Every refusal looks alike and
        does the same constant work: both counts are kept, and every condition is evaluated."""
        person = caller.person_id or ""
        mine = self._per_person.get(person, 0)
        refused = (
            (not self._listening) | self._closing | (not person)
            | (mine >= self.timings.per_person) | (self._total >= self.timings.total)
        )
        if refused:
            return None
        stream = ChangeStream(self, person, caller.session_id, reidentify)
        self._streams.add(stream)
        self._per_person[person] = mine + 1
        self._total += 1
        return stream

    def release(self, stream: ChangeStream) -> None:
        """Forget a stream that ended or never ran, and free its slot; idempotent."""
        stream.close()
        stream.ended.set()
        if stream in self._streams:
            self._streams.remove(stream)
            self._total -= 1
            left = self._per_person[stream.person_id] - 1
            if left:
                self._per_person[stream.person_id] = left
            else:
                del self._per_person[stream.person_id]

    async def shutdown(self) -> None:
        """Close every stream and wait until each running one has stopped its tasks."""
        self._closing = True
        running = [stream for stream in self._streams if stream.started]
        self._close_all()
        await asyncio.gather(*(stream.ended.wait() for stream in running))

    def _close_all(self) -> None:
        """Close every stream; one that never ran frees its slot now, and returns if it runs."""
        for stream in tuple(self._streams):
            stream.close()
            if not stream.started:
                self.release(stream)
