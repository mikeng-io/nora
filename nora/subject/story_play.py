"""Play an invented story into a subject: people talk, send pictures and go about, each at the
story's own time and by the entrance the running Nora has for it, and Nora lives beside them.

Time moves as it does for her. Between two events it jumps from one thing she does by herself to
the next; while she answers it runs at the clock's own pace, so what people write meanwhile
reaches her while she is still at it.
"""

from __future__ import annotations

import asyncio
import socket
import time
from collections import defaultdict
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.domain.ports import Roster
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    REGISTRY,
)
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
from nora.subject.story_unit import (
    account_id,
    address,
    body,
    envelope,
    held_picture,
    platforms,
    room_id,
    unit_name,
)
from nora.subject.window_run import RecordedWake, has_poller_tick, run_window

_READING_SECONDS = 180.0
_MOMENT = timedelta(milliseconds=1)


@dataclass(frozen=True, slots=True)
class Lived:
    """What happened between two times of a story."""

    since: datetime
    #: The clock when everything had settled: never before the asked end.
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
    #: What a reflection or a proactive turn has put back for another try, or given up.
    undone: tuple[dict[str, Any], ...] = ()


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


async def spare_compiling(url: str) -> None:
    """On so little data, compiling a query takes longer than running it."""
    engine = create_sql_engine(url, autocommit=True)
    try:
        async with engine.connect() as conn:
            name = conn.dialect.identifier_preparer.quote_identifier(make_url(url).database or "")
            await conn.execute(sa.text(f"ALTER DATABASE {name} SET jit = off"))
    finally:
        await engine.dispose()


class StoryPlayer:
    """Plays the events in `[since, until)`; whatever came before is in the database already.

    What stands at the very time of a decision is what asks for it, so it opens the part after.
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
        self._accounts = {r._platform: r._account_key for r in driver.runtime.readers}
        if (embed := subject.deps.memory_embed) is not None:
            # Its own list names units with a group room; a story may have a private room alone.
            embed._units = lambda: (subject.unit,)
        self._answering: set[asyncio.Task[None]] = set()
        self._tally = _Tally()

    async def play(self, until: datetime) -> Lived:
        since = self._clock()
        self._origin = self._ticked = since
        self._clock.begin_window(since)  # so that it can resume at the first word
        since_ms, until_ms = self._ms(self._since), self._ms(until)
        self._looked_ms = since_ms - 1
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
                    await self._fold()
                else:
                    await self._say(event)
            await self._settle(None)
            await self._live_until(until)
            with self._tally.timed("search_index"):  # once, and not in every copy of this state
                await self._index()
        finally:
            for task in self._answering:
                task.cancel()
            await asyncio.gather(*self._answering, return_exceptions=True)
        with self._tally.timed("readback"):
            await self._require_as_played(until_ms)
            sent, plans, notes = await self._what_she_did(since)
            undone = await self._undone()
        tally = self._tally
        return Lived(
            since=since, until=max(until, self._clock()), said=len(said), looks=tally.looks,
            folds=tally.folds, admitted=tuple(tally.admitted),
            private_turns=tuple(tally.private_turns),
            wakes=tuple(tally.wakes.values()), sent=sent, plans=plans, notes=notes,
            undone=undone,
            seconds={phase: round(s, 3) for phase, s in tally.seconds.items()})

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

    async def _live_until(self, at: datetime) -> None:
        """Let Nora do what is due before `at`, unless she is still answering by then."""
        await self._settle(at)
        if self._answering or self._clock() >= at:
            await self._look_until(at)
            return
        config = self._driver.subject.cfg.cognition
        if not has_poller_tick(self._origin, self._ticked, at, config.tick_seconds):
            self._clock.begin_window(at)
            await self._look_until(at)
            self._advance(at, "story")
            return
        with self._tally.timed("search_index"):
            await self._index()
        looking = self._tally.seconds["places"]
        with self._tally.timed("by_herself"):
            run = await run_window(
                self._driver, self._clock, since=self._origin, until=at, advance=self._advance,
                timeout_seconds=self._window_seconds, on_the_way=self._look_until, goes_on=True)
        # The looks on the way have a phase of their own.
        self._tally.seconds["by_herself"] -= self._tally.seconds["places"] - looking
        self._tally.wakes |= {wake.pass_id: wake for wake in run.wakes}
        self._ticked = at

    async def _look_until(self, at: datetime) -> None:
        """Each look of the collector up to `at`, at its own time."""
        if self._whereabouts is None:
            return
        until_ms = self._ms(at)
        with self._tally.timed("places"):
            for look_ms in self._looks.between(self._looks.at_ms, self._looked_ms, until_ms):
                self._clock.advance_to(datetime.fromtimestamp(look_ms / 1000, UTC))
                await self._whereabouts.look(look_ms)
                self._tally.looks += 1
        self._looked_ms = max(self._looked_ms, until_ms)

    async def _fold(self) -> None:
        with self._tally.timed("places"):
            await given(self._whereabouts).fold()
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

    async def _settle(self, at: datetime | None) -> None:
        """Wait for her answers, but not past `at` on her own clock."""
        with self._tally.timed("answers"):
            while self._answering and (at is None or self._clock() < at):
                left = None if at is None else (at - self._clock()).total_seconds()
                done, self._answering = await asyncio.wait(
                    self._answering, timeout=left, return_when=asyncio.FIRST_COMPLETED)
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

    async def _require_as_played(self, until_ms: int) -> None:
        """Nora must have on record what was said up to now: all of it, in order, and no more."""
        m = MESSAGES.c
        async with self._engine.connect() as conn:
            held = (await conn.execute(sa.select(
                m.ts, m.platform, m.conversation_id, m.body,
            ).where(m.is_nora == 0).order_by(m.ts, m.platform, m.conversation_id))).all()
        where = {room.key: address(self._story, room) for room in self._story.rooms.values()}
        played = sorted((event.stamp_ms, *where[given(event.room)], body(event))
                        for event in self._story.said if event.stamp_ms < until_ms)
        if [tuple(row)[:3] for row in held] != [one[:3] for one in played]:
            raise EvidenceError("story: what Nora has on record is not what was played")
        if any(one[3] not in (row.body or "") for row, one in zip(held, played, strict=True)):
            raise EvidenceError("story: a message is on record with other words")

    async def _what_she_did(
        self, since: datetime,
    ) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
        rooms = {address(self._story, room): room.key
                 for room in self._story.rooms.values()}
        m = MESSAGES.c
        async with self._engine.connect() as conn:
            sent = tuple({
                "room": rooms.get((row.platform, row.conversation_id), "elsewhere"),
                "at_ms": int(row.ts), "text": row.body, "delivery": row.delivery_status,
            } for row in await conn.execute(sa.select(
                m.platform, m.conversation_id, m.ts, m.body, m.delivery_status,
            ).where(m.is_nora == 1, m.ts > self._ms(since)).order_by(m.ts, m.id)))
            plans, notes = [tuple([dict(row) for row in (await conn.execute(
                _written(table, since))).mappings()]) for table in (INTENTION, CLAIM)]
        return sent, plans, notes


    async def _undone(self) -> tuple[dict[str, Any], ...]:
        c = GRAPH_STIMULUS_CLAIM.c
        async with self._engine.connect() as conn:
            return tuple([dict(row) for row in (await conn.execute(sa.select(
                c.claimant, c.kind, c.graph_id, c.state, c.attempts,
            ).where(c.state.in_(("released", "parked"))).order_by(c.claimed))).mappings()])


def _written(table: sa.Table, since: datetime) -> sa.Select[Any]:
    """The rows of one kind of the graph that she wrote since, without what is empty."""
    kept = sa.func.jsonb_strip_nulls(sa.func.to_jsonb(sa.literal_column(f'"{table.name}"')))
    return sa.select(kept.label("row")).select_from(table).where(
        table.c.asserted_at > since - _MOMENT).order_by(table.c.asserted_at, table.c.id)
