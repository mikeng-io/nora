"""Live change streams: each tells one signed-in person THAT something they may see changed.

A change they may not see leaves no trace on their stream: visibility is decided before anything
enters it, keep-alives and checks keep their own fixed schedules, and only the loss of the
listener, which says nothing about whose change it was, closes every stream at once. What they
may see at all is compared at each fixed check, and nothing else moves that comparison.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.changes import (
    CHANGE_SHAPES,
    Change,
    ChangeAudience,
    ChangeFeed,
    ChangeKind,
    ChangeView,
    SharedAudience,
    feed_of,
)

log = logging.getLogger("nora.web.v1.changes")

T = TypeVar("T")
KEEPALIVE = b":\n\n"
Write = Callable[[bytes], Awaitable[None]]
Reidentify = Callable[[], Awaitable[Caller | None] | Caller | None]
Views = Mapping[ChangeFeed, ChangeView]
OutKey = tuple[ContractName, str]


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

    def __post_init__(self) -> None:
        if min(self.keepalive, self.decide, self.check, self.check_timeout, self.life) <= 0:
            raise ValueError("stream intervals are positive")
        if self.decide > self.check_timeout:
            raise ValueError("decisions come at least as often as a check may take")
        if self.check_timeout >= self.check:
            raise ValueError("a check must time out before the next one is due")
        if not 0 < self.per_person < self.total or self.slow_bound < 1:
            raise ValueError("a person may hold fewer streams than the door, and the bound is >= 1")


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


def notice_frame(contract: ContractName, collection: str, kind: ChangeKind) -> bytes:
    """One server-sent event: the contract, the collection and the kind, and nothing else."""
    body = {"contract": contract.value, "collection": collection, "kind": kind.value}
    return b"data: " + json.dumps(body, separators=(",", ":")).encode() + b"\n\n"


def _detached(coro: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    """Run outside the request's context, so its span gains nothing per notice or check."""
    return asyncio.get_running_loop().create_task(coro, context=contextvars.Context())


@dataclass(eq=False)
class ChangeStream:
    """One open stream. Each `decide` interval, what is pending is asked about once per feed; a
    change is sent, as its kind, only if that answer and the baseline, which only the fixed
    checks replace, both show it."""

    # Pending and held changes are the distinct ones since the last grid point or fixed check.
    # No bound closes a stream on them: a hidden change would then have an effect to observe.
    hub: ChangeHub
    person_id: str
    session_id: str | None
    reidentify: Reidentify = field(repr=False)
    _pending: set[Change] = field(default_factory=set, repr=False)
    _held: set[Change] = field(default_factory=set, repr=False)
    _spawned: set[asyncio.Future[Any]] = field(default_factory=set, repr=False)
    started: bool = False
    opening: bool = False
    _baseline: Views = field(default_factory=dict, repr=False)
    _out: dict[OutKey, ChangeKind] = field(default_factory=dict, repr=False)
    _undelivered: int = 0
    _ready: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    ended: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def offer(self, change: Change) -> None:
        """Take a published change for filtering; never waits."""
        if not self._done.is_set():
            self._pending.add(change)

    def close(self) -> None:
        """End the stream; its handler returns and the client reconnects and reads again."""
        self._done.set()

    async def settle(self) -> bool:
        """Ask the first answer, the baseline the fixed checks compare; False if no part of it is
        given. The collections of a part that is not are told of as access changed."""
        deadline = self.hub.clock.time() + self.hub.timings.check_timeout
        views = await self._keep(_detached(self._views(self.hub.audiences, deadline)))
        if views is None or self._done.is_set():
            return False
        self._baseline = views
        for feed in self.hub.audiences.keys() - views.keys():
            self._tell(feed, ChangeKind.ACCESS_CHANGED)
        return True

    async def stop(self) -> None:
        """Close, then cancel and await every task the stream started."""
        self.close()
        while self._spawned:  # what is awaited leaves here, never by a callback still queued
            spawned = tuple(self._spawned)
            self._spawned.difference_update(spawned)
            for future in spawned:
                future.cancel()
            await asyncio.gather(*spawned, return_exceptions=True)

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
            await self.stop()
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
            by = due + timings.check_timeout
            if not await self._within(by, self._session_holds()):
                return
            views = await self._views(self.hub.audiences, by)
            if views is None or self._done.is_set():
                return
            held, self._held = self._held, set()
            self._compare(views)
            self._admit(views, held)  # the session was just asked: all due here goes together

    def _compare(self, views: Views) -> None:
        """Replace the baseline: anything gone is access changed, else anything new is content."""
        # A part that cannot be answered is gone until it can be, and is told of once each way.
        earlier, self._baseline = self._baseline, views
        for feed in {**earlier, **views}:
            view, before = views.get(feed), earlier.get(feed)
            if view is None or before is None or view.lost_since(before):
                self._tell(feed, ChangeKind.ACCESS_CHANGED)
            elif view.gained_since(before):
                self._tell(feed, ChangeKind.CONTENT_CHANGED)

    def _tell(self, feed: ChangeFeed, kind: ChangeKind) -> None:
        """Queue a notice of `kind` for every collection of `feed`."""
        shape = CHANGE_SHAPES.get(feed)
        if shape is not None:
            self._queue([(shape.contract, name) for name in sorted(shape.collections)], kind, 1)

    async def _decide(self, start: float) -> None:
        timings = self.hub.timings
        tick = 1
        while True:
            at = start + tick * timings.decide
            await self.hub.clock.sleep_until(at)
            tick += 1
            batch, self._pending = self._pending, set()
            feeds: dict[ChangeFeed, set[Change]] = {}
            for change in batch:
                feed = feed_of(change)
                if feed is not None:
                    feeds.setdefault(feed, set()).add(change)
            for feed, part in feeds.items():
                # What the baseline does not show is never sent (`_admit` needs both answers),
                # and a check that widens the baseline sends content changed itself: ask nothing.
                shown = {change for change in part if _baseline_shows(self._baseline, change)}
                if shown:
                    self._keep(_detached(self._decide_part(
                        feed, shown, at + timings.check_timeout)))

    async def _decide_part(self, feed: ChangeFeed, part: set[Change], by: float) -> None:
        """Release what `part` may show, or hold it for the next fixed check if unanswered."""
        try:
            views = await self._views((feed,), by)
            if views is not None:
                await self._release(views, part)
                return
        except Exception as exc:  # noqa: BLE001 — never let one change end the stream
            log.info("change decision failed: %s", type(exc).__name__)
        self._held |= part

    async def _release(self, views: Views, batch: set[Change]) -> None:
        """Queue what `views` and the baseline both show, once the session is found to hold."""
        if not any(_shows(views, c) and _shows(self._baseline, c) for c in batch):
            return
        deadline = self.hub.clock.time() + self.hub.timings.check_timeout
        if not await self._within(deadline, self._session_holds()):
            self.close()
            return
        self._admit(views, batch)  # a check may have replaced the baseline meanwhile

    def _admit(self, views: Views, batch: Iterable[Change]) -> None:
        """Queue each change both answers show; nothing awaits between this test and the queue."""
        shown = [c for c in batch if _shows(views, c) and _shows(self._baseline, c)]
        for kind in ChangeKind:
            of_kind = [c for c in shown if c.kind is kind]
            if of_kind:
                keys = [(c.contract, name) for c in of_kind for name in c.collections]
                self._queue(keys, kind, _count(of_kind))

    def _queue(self, keys: Iterable[OutKey], kind: ChangeKind, count: int) -> None:
        """Wait to be sent; access changed replaces content changed, never the reverse."""
        for key in keys:
            if kind is ChangeKind.ACCESS_CHANGED:
                self._out[key] = kind
            else:
                self._out.setdefault(key, kind)
        self._undelivered += count
        if self._undelivered > self.hub.timings.slow_bound:
            self.close()  # past the bound nothing waiting is dropped: the stream ends instead
            return
        self._ready.set()

    async def _sender(self, write: Write) -> None:
        while True:
            await self._ready.wait()
            self._ready.clear()
            frames, self._out, self._undelivered = sorted(self._out.items()), {}, 0
            await self._send(write, b"".join(
                notice_frame(contract, name, kind) for (contract, name), kind in frames))

    async def _within(self, deadline: float, work: Awaitable[T]) -> T | None:
        """`work`'s answer, or None if it fails, misses `deadline` or the stream closes first."""
        # What is cancelled here is awaited when the stream ends, so it cannot move a deadline.
        job = self._keep(asyncio.ensure_future(work))
        timer = self._keep(asyncio.ensure_future(self.hub.clock.sleep_until(deadline)))
        closed = self._keep(asyncio.ensure_future(self._done.wait()))
        racing: set[asyncio.Future[Any]] = {job, timer, closed}
        try:
            await asyncio.wait(racing, return_when=asyncio.FIRST_COMPLETED)
            if not job.done() or job.cancelled() or job.exception() is not None:
                return None
            return job.result()
        finally:
            for future in racing:
                future.cancel()

    async def _session_holds(self) -> bool:
        answer = self.reidentify()
        caller = await answer if inspect.isawaitable(answer) else answer
        return (isinstance(caller, Caller) and caller.kind is CallerKind.PERSON
                and caller.person_id == self.person_id and caller.session_id == self.session_id)

    async def _views(self, feeds: Iterable[ChangeFeed], by: float) -> Views | None:
        """Each feed's view that is answered until `by`; None if there are rules and none is."""
        # All are asked at once. A person's own lines ask one thing about access, on their own, so
        # chat never waits for the answer about everything else, which the others share.
        asked = set(feeds) & self.hub.audiences.keys()
        lines = asked & {ChangeFeed.LINES}
        asking: dict[int, asyncio.Future[ChangeView | None]] = {}
        for feed in lines:
            self._ask(feed, by, asking)
        with self.hub.one_question() if len(asked - lines) > 1 else nullcontext():
            for feed in asked - lines:
                self._ask(feed, by, asking)
        await asyncio.gather(*asking.values())
        views: dict[ChangeFeed, ChangeView] = {}
        for feed in asked:
            audience = self.hub.audiences[feed]
            view = asking[id(_asked_of(audience))].result()
            if view is not None:
                views[feed] = (audience.seen_as(view) if isinstance(audience, SharedAudience)
                               else view)
        return views if views or not asked else None

    def _ask(
        self, feed: ChangeFeed, by: float, asking: dict[int, asyncio.Future[ChangeView | None]],
    ) -> None:
        """Ask one part's view until `by`, once for all parts told from the same answer."""
        source = _asked_of(self.hub.audiences[feed])
        if id(source) not in asking:  # The task takes the block it is made in with it.
            asking[id(source)] = self._keep(
                asyncio.ensure_future(self._within(by, source.reach(self.person_id))))


def _asked_of(audience: ChangeAudience) -> ChangeAudience:
    return audience.source if isinstance(audience, SharedAudience) else audience


def _count(changes: list[Change]) -> int:
    """What a batch adds to the undelivered count."""
    # A write's holdings come in as many payloads as their size needs, so all of a batch's count
    # once; every other change counts on its own.
    holdings = sum(feed_of(change) is ChangeFeed.HOLDINGS for change in changes)
    return len(changes) - holdings + min(holdings, 1)


def _baseline_shows(baseline: Views, change: Change) -> bool:
    try:
        return _shows(baseline, change)
    except Exception as exc:  # noqa: BLE001 — a change no rule can read is shown to nobody
        log.info("change unreadable by its view: %s", type(exc).__name__)
        return False


def _shows(views: Views, change: Change) -> bool:
    feed = feed_of(change)
    return feed is not None and feed in views and views[feed].sees(change)


class ChangeHub:
    """Every open stream of one door, fed by the listener. Satisfies `ChangeReceiver`."""

    def __init__(
        self,
        audiences: Mapping[ChangeFeed, ChangeAudience],
        timings: ChangeTimings,
        clock: Clock | None = None,
        one_question: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> None:
        self.audiences = dict(audiences)
        #: Whatever the audiences ask within it is put to access together.
        self.one_question = one_question
        self.timings = timings
        self.clock: Clock = clock if clock is not None else LoopClock()
        self._streams: set[ChangeStream] = set()
        self._per_person: dict[str, int] = {}
        self._total = 0
        self._listening = False
        self._closing = False

    def received(self, change: Change) -> None:
        for stream in tuple(self._streams):
            stream.offer(change)

    def missed(self) -> None:
        self._close_all()

    def listening(self, on: bool) -> None:
        self._listening = on
        if not on:
            self._close_all()

    async def open(self, caller: Caller, reidentify: Reidentify) -> ChangeStream | None:
        """Claim a slot, then set the stream's baseline; None if refused or the baseline is not
        answered in time, and then the slot is free again before this returns."""
        stream = self.claim(caller, reidentify)
        if stream is None:
            return None
        stream.opening, settled = True, False
        try:
            settled = await stream.settle()
        finally:
            stream.opening = False
            if not settled:
                try:
                    await stream.stop()
                finally:
                    self.release(stream)
        return stream if settled else None

    def claim(self, caller: Caller, reidentify: Reidentify) -> ChangeStream | None:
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
        running = [stream for stream in self._streams if stream.started or stream.opening]
        self._close_all()
        await asyncio.gather(*(stream.ended.wait() for stream in running))

    def _close_all(self) -> None:
        """Close every stream; one that never ran frees its slot now, and returns if it runs."""
        for stream in tuple(self._streams):
            stream.close()
            if not stream.started and not stream.opening:
                self.release(stream)
