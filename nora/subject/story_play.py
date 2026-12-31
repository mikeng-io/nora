"""Play an invented story into a subject: people talk, send pictures and go about, each at the
story's own time and by the entrance the running Nora has for it, and Nora lives beside them.

Between two events time jumps from one thing she does by herself to the next. While she answers it
runs at its own pace, so what people write reaches her meanwhile, a reply to her words too.
"""

from __future__ import annotations

import asyncio
import socket
import time
from collections import defaultdict
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.domain.ports import Roster
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.schema import MESSAGES
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import DECLINED_AT_ADMISSION, JourneyDriver
from nora.subject.obtain import SemanticClock
from nora.subject.story import Event, Story, given
from nora.subject.story_places import Looks, Whereabouts
from nora.subject.story_private import PrivateRooms
from nora.subject.story_quiet import QuietRooms
from nora.subject.story_readback import (
    Called,
    called_forth,
    require_as_played,
    require_nothing_later,
    what_she_did,
    written_ids,
)
from nora.subject.story_unit import (
    account_id,
    envelope,
    held_picture,
    platforms,
    room_id,
    unit_name,
)
from nora.subject.window_run import RecordedWake, has_poller_tick, left_undone, run_window
from nora.subject.write_clock import prepare_story_write_clock

_READING_SECONDS = 180.0
#: How often to look for a reply while she answers: none is due within a minute of her words.
_LISTEN_SECONDS = 20.0
#: So that people and Nora do not talk for ever.
_MOST_REPLIES = 50


@dataclass(frozen=True, slots=True)
class Lived:
    """What happened between two times of a story."""

    since: datetime
    until: datetime
    said: int
    looks: int
    folds: int
    #: The bridge's event of each message.
    admitted: tuple[str, ...]
    #: The tag of the turn that each private message was owed.
    private_turns: tuple[str, ...]
    wakes: tuple[RecordedWake, ...]
    seconds: dict[str, float]
    #: What Nora sent, planned and noted meanwhile.
    sent: tuple[dict[str, Any], ...] = ()
    plans: tuple[dict[str, Any], ...] = ()
    notes: tuple[dict[str, Any], ...] = ()
    #: The replies said in this part, each with the message of Nora's that called it forth.
    replies: tuple[dict[str, Any], ...] = ()


@dataclass
class _Tally:
    looks: int = 0
    folds: int = 0
    admitted: list[str] = field(default_factory=list)
    private_turns: list[str] = field(default_factory=list)
    wakes: dict[str, RecordedWake] = field(default_factory=dict)
    seconds: dict[str, float] = field(default_factory=lambda: defaultdict(float))

    @contextmanager
    def timed(self, phase: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        finally:
            self.seconds[phase] += time.monotonic() - started


async def require_empty(url: str) -> None:
    """A story begins in a database that knows nobody and nothing."""
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            for table in (MESSAGES, REGISTRY):
                if (await conn.execute(sa.select(sa.exists().select_from(table)))).scalar_one():
                    raise EvidenceError("story: the database it begins in is not empty")
    finally:
        await engine.dispose()


async def prepare_story_database(url: str) -> None:
    """Every write is at the story's time. On so little data, compiling a query takes longer than
    running it."""
    await prepare_story_write_clock(url)
    engine = create_sql_engine(url, autocommit=True)
    try:
        async with engine.connect() as conn:
            name = conn.dialect.identifier_preparer.quote_identifier(make_url(url).database or "")
            await conn.execute(sa.text(f"ALTER DATABASE {name} SET jit = off"))
    finally:
        await engine.dispose()


class StoryPlayer:
    """Plays the events in `[since, until)`; whatever came before is in the database already.

    What stands at the very time of a decision is what asks for it, so it opens the part after,
    and what Nora still does at the end is done at that very time.
    """

    def __init__(
        self, story: Story, driver: JourneyDriver, clock: SemanticClock, *, since: datetime,
        advance: Callable[[datetime, str], None], pictures_read: bool, window_seconds: float,
    ) -> None:
        """`since`: where the part before ended; the clock may stand later, when an answer took
        longer. `pictures_read`: a model reads the picture files, not only their description."""
        subject = driver.subject
        if subject.unit != unit_name(story):
            raise EvidenceError("story: the subject lives in another unit")
        self._story, self._driver, self._clock, self._since = story, driver, clock, since
        self._advance, self._pictures_read = advance, pictures_read
        self._window_seconds = window_seconds
        self._deps, self._engine = subject.deps, driver.engine
        registration = subject.deps.record_store._engine.get_execution_options().get(
            "item_registration")
        self._looks = Looks.of(story)
        self._whereabouts = (Whereabouts(story, subject.cfg, driver.engine, registration)
                             if story.spans else None)
        self._media = SqlMediaObjectStore(driver.engine)
        self._private = (PrivateRooms(driver)
                         if any(room.direct for room in story.rooms.values()) else None)
        self._own = {p: subject.deps.registry.identity_for(p).primary for p in platforms(story)}
        self._accounts = dict(driver.runtime.accounts)
        if (embed := subject.deps.memory_embed) is not None:
            # Its own list names units with a group room; a story may have a private room alone.
            embed._units = lambda: (subject.unit,)
        self._quiet = QuietRooms(driver.engine, subject.cfg)
        self._answering: set[asyncio.Task[None]] = set()
        self._tally = _Tally()
        self._folds: list[int] = []
        #: The replies said in this part. The record may not hold the last of them yet.
        self._replied: list[str] = []

    async def play(self, until: datetime) -> Lived:
        since = self._clock()
        self._origin = self._ticked = since
        self._clock.begin_window(since)  # so that it can resume at the first word
        self._clock.end_at(until)
        since_ms, until_ms = self._ms(self._since), self._ms(until)
        self._looked_ms, self._until_ms = since_ms - 1, until_ms
        before = await written_ids(self._engine)
        with self._tally.timed("setup"):
            await self._set_up(since)
        said = [e for e in self._story.said if since_ms <= e.stamp_ms < until_ms]
        # What the collector saw is folded before somebody speaks at the same time.
        moments: list[tuple[int, int, Event | None]] = sorted(
            [(e.stamp_ms, 1, e) for e in said]
            + [(at, 0, None) for at in self._looks.between(
                self._looks.folds_ms, since_ms - 1, until_ms - 1)],
            key=lambda moment: moment[:2])
        await self._analyze()
        analyzed = 8
        try:
            for number, (at_ms, _, event) in enumerate(moments):
                if number == 2 * analyzed:
                    analyzed = number
                    await self._analyze()
                await self._live_until(datetime.fromtimestamp(at_ms / 1000, UTC))
                if event is None:
                    await self._fold(at_ms)
                else:
                    await self._say(event)
            await self._live_until(until, ends=True)
            with self._tally.timed("search_index"):  # once, and not in every copy of this state
                await self._index()
        finally:
            for task in self._answering:
                task.cancel()
            await asyncio.gather(*self._answering, return_exceptions=True)
        with self._tally.timed("readback"):
            await self._require_whole(until)
            did = await what_she_did(self._engine, self._story, before)
            called = await self._called(until)
        tally = self._tally
        return Lived(
            since=since, until=until, said=len(said), looks=tally.looks,
            folds=tally.folds, admitted=tuple(tally.admitted),
            private_turns=tuple(tally.private_turns),
            wakes=tuple(tally.wakes.values()), **did,
            replies=tuple({
                "id": one.event.id, "room": one.event.room, "who": one.event.who,
                "at_ms": one.event.stamp_ms, "to": {"at_ms": one.to_ms, "text": one.to_text},
            } for one in called),
            seconds={phase: round(s, 3) for phase, s in tally.seconds.items()})

    async def _require_whole(self, until: datetime) -> None:
        """By the database: all was played, all that was due is done, and nothing is later."""
        await self._quiet.require_ended(self._since, until)
        await require_as_played(self._engine, self._story, self._until_ms)
        if self._whereabouts is not None:
            await self._whereabouts.require_kept(
                self._ms(self._since), self._until_ms, self._folds)
        if undone := await left_undone(
                self._driver, self._clock, since=self._origin, until=until):
            raise EvidenceError(f"story: she left undone: {', '.join(undone)}")
        await require_nothing_later(self._engine, until)

    @staticmethod
    def _ms(at: datetime) -> int:
        return int(at.timestamp() * 1000)

    async def _set_up(self, at: datetime) -> None:
        """What a running Nora has on record before the first word: her settings, who is where."""
        story, revisions = self._story, SqlRevisionStore(self._engine)
        cfg = self._driver.subject.cfg
        for path in (Path(cfg.policy_file), Path(cfg.identity_file),
                     Path(cfg.policy_file).with_name("config.toml")):
            await revisions.record_config(
                file=path.name, path=path.name, content=path.read_text(encoding="utf-8"),
                loaded_at=at, hostname=socket.gethostname(), changed=True)
        rosters = SqlRoomRosterStore(self._engine)
        for room in story.rooms.values():
            if room.direct:
                continue
            accounts = [story.people[who].accounts[room.platform] for who in room.people]
            forms = [frozenset({account_id(room.platform, account)}) for account in accounts]
            await rosters.record(
                platform=room.platform, conversation_id=room_id(story, room), observed_at=at,
                roster=Roster(available=True,
                              members=(*forms, frozenset({self._own[room.platform]}))))
        # A copy of a kept state has the pictures' readings, not their bytes.
        if self._deps.blobs is not None:
            for event in story.said:
                if event.kind == "picture" and event.stamp_ms < self._ms(self._since):
                    await self._deps.blobs.put(data=held_picture(event)[1])

    async def _live_until(self, at: datetime, *, ends: bool = False) -> None:
        """Let Nora do what is due before `at`, and say each reply that she calls forth."""
        while True:
            with self._clock.held():  # the queue of a running Nora is done with this by now
                look = await self._quiet.next(at)
            to = at if look is None else max(look.at, self._clock())
            if (reply := await self._live_on(to, ends=ends and look is None)) is not None:
                if len(self._replied) == _MOST_REPLIES:
                    raise EvidenceError(f"story: more than {_MOST_REPLIES} replies in one part")
                self._replied.append(reply.id)
                await self._say(reply)
            elif look is None:
                return
            else:
                self._clock.resume()
                self._clock.advance_to(max(look.at, self._clock()))
                with self._clock.held():
                    await self._quiet.take(look)
                self._answering.add(asyncio.create_task(self._quiet.ended(look)))

    async def _live_on(self, before: datetime, *, ends: bool) -> Event | None:
        """Live until then, or to an earlier reply; where the part `ends`, answer beyond it."""
        reply = await self._settle(before, ends=ends)
        at, ends = (before, ends) if reply is None else (reply.at, False)
        if self._answering or (self._clock() >= at and not ends):
            await self._look_until(at)
            return reply
        config = self._driver.subject.cfg.cognition
        if not ends and not has_poller_tick(self._origin, self._ticked, at, config.tick_seconds):
            self._clock.begin_window(at)
            await self._look_until(at)
            self._advance(at, "story")
            return reply
        with self._tally.timed("search_index"):
            await self._index()
        looking = self._tally.seconds["places"]
        with self._tally.timed("by_herself"):
            run = await run_window(
                self._driver, self._clock, since=self._origin, until=at, advance=self._advance,
                timeout_seconds=self._window_seconds, on_the_way=self._look_until, goes_on=True,
                nearer=self._nearer if self._story.replies else None)
        # The looks on the way have a phase of their own.
        self._tally.seconds["by_herself"] -= self._tally.seconds["places"] - looking
        self._tally.wakes |= {wake.pass_id: wake for wake in run.wakes}
        reply = await self._due(before)
        self._ticked = at if reply is None else reply.at
        return reply

    async def _due(self, before: datetime) -> Event | None:
        """The next reply that is still to be said and has its time before then."""
        return next((one.event for one in await self._called(before)
                     if one.event.id not in self._replied), None)

    async def _called(self, before: datetime) -> tuple[Called, ...]:
        """This part's replies up to then. Those of an earlier time were said by the part before."""
        return await called_forth(
            self._engine, self._story, since_ms=self._ms(self._since), until_ms=self._ms(before))

    async def _nearer(self, until: datetime) -> datetime:
        reply = await self._due(until)
        return until if reply is None else reply.at

    async def _look_until(self, at: datetime) -> None:
        """Each look of the collector up to `at`, at its own time."""
        if self._whereabouts is None:
            return
        # A look at the very end of the part shows what begins then, and opens the next.
        until_ms = min(self._ms(at), self._until_ms - 1)
        with self._tally.timed("places"):
            for look_ms in self._looks.between(self._looks.at_ms, self._looked_ms, until_ms):
                self._clock.advance_to(datetime.fromtimestamp(look_ms / 1000, UTC))
                await self._whereabouts.look(look_ms)
                self._tally.looks += 1
        self._looked_ms = max(self._looked_ms, until_ms)

    async def _fold(self, at_ms: int) -> None:
        with self._tally.timed("places"):
            await given(self._whereabouts).fold(at_ms)
        self._folds.append(at_ms)
        self._tally.folds += 1

    async def _analyze(self) -> None:
        """Statistics for the planner, which a running Nora's database gathers by itself."""
        with self._tally.timed("statistics"):
            async with self._engine.begin() as conn:
                await conn.execute(sa.text("ANALYZE"))

    async def _index(self) -> None:
        """Bring her search up to date, as the running loop has it within its minute."""
        embed = self._deps.memory_embed
        while embed is not None and await embed.run_once():
            pass

    async def _settle(self, before: datetime, *, ends: bool) -> Event | None:
        """Wait for her answers until then on her clock, or for all; a reply due earlier ends it."""
        with self._tally.timed("answers"):
            while True:
                reply = await self._due(before)
                at = before if reply is None else reply.at
                left = (at - self._clock()).total_seconds()
                if not self._answering or (left <= 0 and (reply is not None or not ends)):
                    return reply
                waits = [left] if left > 0 else []
                if self._story.replies:
                    waits.append(_LISTEN_SECONDS)
                done, self._answering = await asyncio.wait(
                    self._answering, timeout=min(waits, default=None),
                    return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()

    async def _say(self, event: Event) -> None:
        private = self._private if self._story.rooms[given(event.room)].direct else None
        with self._tally.timed("search_index"):
            await self._index()
        with self._tally.timed("said"):
            sent = await private.upload(event) if private is not None else None
            digest = None
            if event.kind == "picture":
                digest = sent[1] if sent is not None else held_picture(event)[0]
                if not (self._pictures_read and event.file):
                    await self._media.comprehend(
                        sha256=digest, title="", description=given(event.description), content="",
                        model=self._driver.subject.cfg.media.vision_model)
                    digest = None
            # She may still be at an earlier answer, which moved the clock past this event.
            self._clock.resume()
            self._clock.advance_to(datetime.fromtimestamp(event.stamp_ms / 1000, UTC))
            if private is not None:
                row = await private.say(event, sent[0] if sent is not None else None)
                waiting = self._told(private, row, len(self._answering))
            else:
                waiting = self._admitted(event, await self._driver.enqueue_declared(envelope(
                    self._story, event, own=self._own, accounts=self._accounts)),
                    len(self._answering))
        self._answering.add(asyncio.create_task(self._answered(waiting, digest)))

    async def _answered(self, waiting: Coroutine[Any, Any, None], picture: str | None) -> None:
        """`picture`: the digest of one that a model still has to read."""
        await waiting
        if picture is not None:
            await self._read(picture)

    async def _told(self, private: PrivateRooms, row: int, behind: int) -> None:
        self._tally.private_turns.append(await private.answered(row, behind=behind))

    async def _admitted(self, event: Event, canonical: Any, behind: int) -> None:
        admitted, _ = await self._driver.settled_declared(canonical, behind=behind)
        if admitted.get("outcome") == DECLINED_AT_ADMISSION:
            why = admitted.get("outcome_reason") or "no reason given"
            raise EvidenceError(f"story: {event.id} was declined at admission ({why})")
        self._tally.admitted.append(str(admitted["id"]))

    async def _read(self, digest: str) -> None:
        """A picture is read beside the talk; nothing goes on before it is, or cannot be."""
        async with asyncio.timeout(_READING_SECONDS):
            while (reader := self._deps.owed_readings) is not None and reader.is_reading(digest):  # noqa: ASYNC110 — it tells nobody
                await asyncio.sleep(0.05)
        found = await self._media.lookup(sha256s=(digest,))
        held = found.objects.get(digest)
        if held is None or not held.comprehended:
            raise EvidenceError("story: a picture was not read")
