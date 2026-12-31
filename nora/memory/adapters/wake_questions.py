"""What a wake finds: each talk, picture and post that came in asks for its like, by meaning and by
words, and the notes this brings lead on to what they cite and to the entities they are about."""

import asyncio
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import chain

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_entities import nearest_entities, notes_about, versions_of
from nora.memory.adapters.query_engine_load import load_selected
from nora.memory.adapters.query_engine_matches import _INACTIVE, exchange_rows
from nora.memory.adapters.query_engine_search import stored_vector
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.app.member_reads import raw_text
from nora.memory.app.retrieval import fused
from nora.memory.domain.query_engine import (
    GraphReadBudget,
    GraphReadResult,
    GraphReadTime,
    GraphRow,
    SeedWindow,
)
from nora.memory.domain.registration import SEARCHABLE_SOURCES
from nora.memory.domain.retrieval import (
    RETRIEVAL_TIMEOUT_SECONDS,
    Candidates,
    ReadingRoom,
    RetrievalResult,
    RetrievedRow,
)

log = logging.getLogger("nora.memory.query")

#: Each question is one search by meaning and one by words.
MAX_QUESTIONS = 6
#: How many of the nearest notes lead on, how many entities are shown, and of how many of these
#: how many notes are named.
LEADING_NOTES, MAX_ENTITIES, WITH_NOTES, NOTES_OF_EACH = 8, 20, 8, 3
_LED_TO = frozenset({"graph_exchange", "media_item", "social_item", "entity"})
#: Who said a line of a talk: a name would bring everything that person ever said.
_SPEAKER = re.compile(r"^[^:\n]*: ", re.MULTILINE)


#: The parts of a wake's questions in their order, and by which share of the time each has to end.
#: What one does not need is there for those after it. Without the first the others have nothing to
#: ask, so it may take half, and theirs are shares of what it leaves.
_PARTS = {"questions": 0.5, "meaning": 0.4, "words": 0.6, "notes": 0.7, "records": 0.8,
          "nearest_entities": 0.9, "entities": 1.0}


class SqlWakeQuestions:
    def __init__(
        self, engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy, model: str,
        *, titles: bool = False,
    ) -> None:
        self._titles = titles
        self._engine = SqlGraphQueryEngine(engine, access, lineage)
        self._model = model

    async def add_to(
        self, base: RetrievalResult, came_in: tuple[str, ...], room: ReadingRoom,
        concerns: frozenset[str], as_of: datetime | None, now: datetime, until: float,
    ) -> RetrievalResult:
        """The finished read `base` with what is like its input, in half the places its walk had.
        Whatever happens here until the event-loop time `until`, no row is lost to it."""
        if not came_in:
            return replace(base, entities=())
        bounds = base.bounds
        walked = sorted((row for row in base.rows if row.distance), key=lambda row: row.distance)
        free = max(len(walked), bounds.rows - len(base.rows) + len(walked))
        got = _Asked(came_in, self._model, self._titles, free // 2, bounds.fan_out, {*came_in, *(
            row.graph_id for part in (base, base.claims) if part for row in part.rows)})
        time = GraphReadTime(
            bounds.ceiling or now, bounds.ceiling, as_of if bounds.ceiling is None else None,
            SeedWindow(bounds.since, bounds.until))
        size, start = 2 * bounds.rows, asyncio.get_running_loop().time()
        budget = GraphReadBudget(
            size, size, 8, 2 * size * (bounds.fan_out + 1), size, RETRIEVAL_TIMEOUT_SECONDS)
        for part, share in _PARTS.items():
            # Each reads by itself: a statement that fails or is stopped takes its connection along.
            got.part = part
            try:
                async with (
                    asyncio.timeout_at(start + share * (until - start)),
                    # A thing is not of a day, so only the clock bounds a search for one.
                    self._engine.open_audience(room, concerns, replace(
                        time, seed_window=None) if part == "nearest_entities" else time, budget,
                    ) as read,
                ):
                    read.context = True
                    await getattr(got, part)(read)
                    if read.left_out:
                        got.missed()
            except TimeoutError:
                got.missed("time")
            except Exception as exc:  # noqa: BLE001 - what is there already stays
                log.warning("the %s of a wake failed: %s", part, type(exc).__name__)
                got.missed()
            if part == "questions":
                start = asyncio.get_running_loop().time()
        # What is found takes the places of what the walk reached last; nothing found takes none.
        far = {row.graph_id for row in walked[free - len(got.rows):]}
        limits = (*base.limits, *(("rows",) if far else ()), *(("depth",) if got.rows else ()))
        return replace(
            base, rows=(*(row for row in base.rows if row.graph_id not in far), *got.rows),
            status="partial" if got.cause or limits else base.status,
            limits=tuple(dict.fromkeys(limits)),
            cause=", ".join(filter(None, (base.cause, got.cause))) or None,
            new_count=base.new_count - len(far) + len(got.rows),
            # None there are is told only where everything was looked at.
            entities=got.things or (None if got.cause else ()),
        )


@dataclass(slots=True)
class _Asked:
    """What one wake asks and has found so far. Each part leaves what it has as it goes, so what is
    slow or fails takes nothing of the others along."""

    came_in: tuple[str, ...]
    model: str
    titles: bool
    places: int
    fan_out: int
    known: set[str]
    texts: tuple[GraphRow, ...] = ()
    vectors: dict[str, list[float]] = field(default_factory=dict)
    #: By question, what each search brought.
    lists: dict[str, list[Sequence[GraphRow]]] = field(default_factory=dict)
    led_to: list[Sequence[GraphRow]] = field(default_factory=list)
    rows: tuple[RetrievedRow, ...] = ()
    things: tuple[tuple[RetrievedRow, tuple[RetrievedRow, ...]], ...] = ()
    part: str = ""
    #: All that is missing: what one part lost says nothing of the others.
    causes: dict[str, None] = field(default_factory=dict)

    @property
    def cause(self) -> str | None:
        return ", ".join(self.causes) or None

    def missed(self, how: str = "unread") -> None:
        self.causes[f"{self.part}_{how}"] = None

    def take(self, found: GraphReadResult[GraphRow]) -> tuple[GraphRow, ...]:
        """The rows of a read, and in the cause that it could not read all it was to read."""
        # That a search for the nearest finds more than it brings is no lack.
        if found.status == "unavailable" or (
                found.stop and found.stop.operation not in ("lexical", "vector")):
            self.missed()
        return found.values

    async def questions(self, read: SqlGraphRead) -> None:
        rows = [row for row in self.take(await read.open_rows(
            self.came_in, projection="structure")) if not row.deleted_source]
        messages = tuple(row.graph_id for row in rows if row.source == "messages")
        talks = await exchange_rows(read, messages)
        asking = tuple(dict.fromkeys(
            row.graph_id for part in (
                talks.values(),
                (row for row in rows if row.source in ("media_item", "social_item")))
            for row in sorted(part, key=_newest, reverse=True)))
        if len(talks) < len(messages) or len(asking) > MAX_QUESTIONS:
            self.missed()
        self.known.update(asking)
        self.lists = {key: [] for key in asking[:MAX_QUESTIONS]}
        self.texts = self.take(await read.open_rows(tuple(self.lists)))
        for key in self.lists:
            vector = await stored_vector(read._conn, read.unit, read._time, self.model, key)
            if vector is None:
                self.causes["question_without_vector"] = None
            else:
                self.vectors[key] = vector

    async def meaning(self, read: SqlGraphRead) -> None:
        for key, vector in self.vectors.items():
            self.lists[key].append(self.take(await read.vector(vector, self.model)))

    async def words(self, read: SqlGraphRead) -> None:
        for row in self.texts:
            if said := _said(row):
                self.lists[row.graph_id].append(
                    self.take(await read.lexical(said, titles=self.titles)))

    async def notes(self, read: SqlGraphRead) -> None:
        """For each of the nearest notes what it cites and is about, the newest first."""
        notes = self._ranked(lambda row: row.kind in ("claim", "intention"))[:LEADING_NOTES]
        links, ends = await read.edge_batch(notes, ("cites", "about"))
        self.take(links)
        ends |= await exchange_rows(read, tuple(
            key for key, row in ends.items() if row.source == "messages"))
        heads, cut = await advance_revisions(
            read, {key: row for key, row in ends.items() if row.kind == "entity"})
        if cut:
            self.missed()
        ends = {key: row for key, row in ends.items() if row.kind != "entity"} | heads
        for note in notes:
            led = {row.graph_id: row for link in links.values
                   if (edge := link.edge) and edge.source == note
                   and (row := ends.get(edge.target)) and row.source in _LED_TO
                   and row.state not in _INACTIVE and not row.deleted_source}
            self.led_to.append(sorted(led.values(), key=_newest, reverse=True))

    async def records(self, read: SqlGraphRead) -> None:
        keys = self._ranked(lambda row: row.kind != "entity" and row.graph_id not in self.known)
        self.rows = tuple(row for row in await self._load(read, keys[:self.places], self.fan_out)
                          if row.graph_id not in self.known)

    async def nearest_entities(self, read: SqlGraphRead) -> None:
        for key, vector in self.vectors.items():
            self.lists[key].append(
                self.take(await nearest_entities(read, vector, self.model, MAX_ENTITIES)))

    async def entities(self, read: SqlGraphRead) -> None:
        keys = self._ranked(lambda row: row.kind == "entity" and row.pointer is None)
        things = [row for row in await self._load(read, keys[:2 * MAX_ENTITIES], 1)
                  if row.pointer_kind is None and isinstance(row.content, dict)
                  and not row.content.get("no_member")][:MAX_ENTITIES]
        self.things = tuple((row, ()) for row in things)
        versions, whole = await versions_of(
            read, tuple(row.graph_id for row in things[:WITH_NOTES]))
        if not whole:
            self.missed()
        about = {head: await notes_about(read, ids, NOTES_OF_EACH)
                 for head, ids in versions.items()}
        keys = tuple(dict.fromkeys(chain.from_iterable(about.values())))
        called = {note.graph_id: _title(note, read._time.event_ceiling)
                  for note in self.take(await read.open_rows(keys))}
        notes = {row.graph_id: replace(row, content={"text": called[row.graph_id]})
                 for row in await self._load(read, keys, 1) if called.get(row.graph_id)}
        self.things = tuple((row, tuple(
            notes[key] for key in about.get(row.graph_id, ()) if key in notes)) for row in things)

    async def _load(
        self, read: SqlGraphRead, keys: tuple[str, ...], fan_out: int,
    ) -> list[RetrievedRow]:
        """These rows as they stand in this read, which is later than those that found them."""
        # What was replaced since comes as what replaced it, and what is over or gone not at all.
        stand = [row.graph_id for row in self.take(await read.resolve_rows(
            keys, retain_inactive_anchor=False)) if not row.deleted_source]
        rows = [row for row in await load_selected(
            read, dict.fromkeys(stand, 0), frozenset(), fan_out=fan_out) if not row.unavailable]
        if len(rows) < len(stand):
            self.missed()
        return rows

    def _ranked(self, keep: Callable[[GraphRow], bool]) -> tuple[str, ...]:
        """The rows to keep, those first that most searches agree on."""
        # What one talk found is joined first, so that no talk outweighs the others.
        return fused(*(fused(*(
            Candidates(tuple(row.graph_id for row in rows if keep(row))) for rows in lists
        )) for lists in (*self.lists.values(), self.led_to))).ids


def _newest(row: GraphRow) -> datetime:
    return row.event_time or datetime.min.replace(tzinfo=UTC)


def _said(row: GraphRow) -> str:
    """The words of a talk, picture or post as it stands at the clock."""
    image = row.image or {}
    text = " ".join(str(image[key]) for key in SEARCHABLE_SOURCES[row.source] if image.get(key))
    return _SPEAKER.sub("", text) if row.source == "graph_exchange" else text


def _title(note: GraphRow, at: datetime | None) -> str:
    """What a note was called at the clock, or its text."""
    image = note.image or {}
    given = image.get("parts_checked_at")
    known = at is None or given is None or datetime.fromisoformat(str(given)) <= at
    return str((known and image.get("title")) or raw_text(note) or "")
