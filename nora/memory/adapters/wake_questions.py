"""What a wake finds: each talk, picture and post that came in asks for its like, by meaning and by
words, and the notes this brings lead on to what they cite and to the entities they are about."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import chain
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.prompt import one_line
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_load import load_selected
from nora.memory.adapters.query_engine_matches import (
    exchange_rows,
    nearest_entities,
    notes_about,
)
from nora.memory.adapters.query_engine_search import stored_vector
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.app.member_reads import raw_text
from nora.memory.app.retrieval import fused
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, GraphRow, SeedWindow
from nora.memory.domain.registration import SEARCHABLE_SOURCES
from nora.memory.domain.retrieval import (
    RETRIEVAL_TIMEOUT_SECONDS,
    Candidates,
    ReadingRoom,
    RetrievalResult,
    RetrievalUnavailableError,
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


@dataclass(slots=True)
class _Found:
    """What is there so far, so that what fails later takes nothing of it along."""

    rows: tuple[RetrievedRow, ...] = ()
    entities: tuple[tuple[RetrievedRow, tuple[str, ...]], ...] | None = None
    cause: str | None = None
    #: What is being read, for the name of what goes wrong.
    part: str = "questions"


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
        walked = sorted((row for row in base.rows if row.distance), key=lambda row: row.distance)
        free = max(len(walked), base.bounds.rows - len(base.rows) + len(walked))
        if not came_in:
            return replace(base, entities=())
        got = _Found()
        try:
            async with asyncio.timeout_at(until):
                await self._find(got, base, came_in, room, concerns, as_of, now, until, free // 2)
        except TimeoutError:
            got.cause = got.cause or f"{got.part}_time"
        except Exception as exc:  # noqa: BLE001 - the pass has its read already
            log.warning("the questions of a wake failed: %s", type(exc).__name__)
            got.cause = got.cause or f"{got.part}_unread"
        # What is found takes the places of what the walk reached last; nothing found takes none.
        far = {row.graph_id for row in walked[free - len(got.rows):]}
        limits = (*base.limits, *(("rows",) if far else ()), *(("depth",) if got.rows else ()))
        return replace(
            base, rows=(*(row for row in base.rows if row.graph_id not in far), *got.rows),
            status="partial" if got.cause or limits else base.status,
            limits=tuple(dict.fromkeys(limits)), cause=base.cause or got.cause,
            new_count=base.new_count - len(far) + len(got.rows), entities=got.entities,
        )

    async def _find(
        self, got: _Found, base: RetrievalResult, came_in: tuple[str, ...], room: ReadingRoom,
        concerns: frozenset[str], as_of: datetime | None, now: datetime, until: float, places: int,
    ) -> None:
        bounds, loop = base.bounds, asyncio.get_running_loop()
        # A third of the time is left for the notes, half of that for loading what was found and
        # looking for entities, and the last quarter for loading those.
        third = (until - loop.time()) / 3
        asking_until = until - third
        time = GraphReadTime(
            bounds.ceiling or now, bounds.ceiling, as_of if bounds.ceiling is None else None,
            SeedWindow(bounds.since, bounds.until))
        size = 2 * bounds.rows
        budget = GraphReadBudget(
            size, size, 8, 2 * size * (bounds.fan_out + 1), size, RETRIEVAL_TIMEOUT_SECONDS)
        opening = room, concerns, time, budget
        async with self._engine.open_audience(*opening) as read:
            read.reuse_retrieval_work()
            opened = await read.open_rows(came_in, projection="structure")
            rows = [row for row in opened.values if not row.deleted_source]
            messages = tuple(row.graph_id for row in rows if row.source == "messages")
            talks = await exchange_rows(read, messages)
            asking = tuple(dict.fromkeys(
                row.graph_id for part in (
                    talks.values(),
                    (row for row in rows if row.source in ("media_item", "social_item")))
                for row in sorted(part, key=lambda row: row.event_time or now, reverse=True)))
            unread = opened.status != "ok" or len(talks) < len(messages)
            got.cause = "questions_unread" if unread or len(asking) > MAX_QUESTIONS else None
            known = {*came_in, *asking, *(
                row.graph_id for part in (base, base.claims) if part for row in part.rows)}
            asked: dict[str, list[Sequence[GraphRow]]] = {key: [] for key in asking[:MAX_QUESTIONS]}
            vectors: dict[str, list[float]] = {}
            for graph_id in asked:
                if loop.time() >= asking_until:
                    got.cause = got.cause or "questions_time"
                    break
                vector = await stored_vector(
                    read._conn, read.unit, time, self._model, graph_id)
                if vector is None:
                    got.cause = got.cause or "question_without_vector"
                    continue
                vectors[graph_id] = vector
                near = await read.vector(vector, self._model)
                if near.status == "unavailable":
                    got.cause = got.cause or "questions_unread"
                asked[graph_id].append(near.values)
            texts = (await read.open_rows(tuple(asked))).values

            async def by_words(apart: SqlGraphRead) -> None:
                for row in texts:
                    if said := _said(row):
                        near = await apart.lexical(said, titles=self._titles)
                        if near.status == "unavailable":
                            got.cause = got.cause or "words_unread"
                        asked[row.graph_id].append(near.values)
            await self._apart(got, "words", opening, asking_until, by_words)
            leading = _ranked(asked.values(), lambda row: row.kind in ("claim", "intention"))
            groups = [*asked.values()]

            async def by_notes(apart: SqlGraphRead) -> None:
                groups.append(await _through(got, apart, leading[:LEADING_NOTES]))
            await self._apart(got, "notes", opening, until - third / 2, by_notes)
            ranked = _ranked(
                groups, lambda row: row.kind != "entity" and row.graph_id not in known)
            got.rows = tuple(row for row in await _load(
                read, ranked[:places], bounds.fan_out) if row.unavailable is None)

            async def by_likeness(apart: SqlGraphRead) -> None:
                for key, vector in vectors.items():
                    asked[key].append(await nearest_entities(
                        apart, vector, self._model, MAX_ENTITIES))
            await self._apart(got, "nearest_entities", opening, until - third / 4, by_likeness)
            got.part = "entities"
            got.entities = await _entities(read, _ranked(
                groups, lambda row: row.kind == "entity" and row.pointer is None))

    async def _apart(
        self, got: _Found, part: str, opening: Any, until: float,
        find: Callable[[SqlGraphRead], Awaitable[None]],
    ) -> None:
        # A statement that is stopped takes its connection along, so a part that may be has its own.
        try:
            async with asyncio.timeout_at(until), self._engine.open_audience(*opening) as read:
                await find(read)
        except TimeoutError:
            got.cause = got.cause or f"{part}_time"
        except Exception as exc:  # noqa: BLE001 - what is found already stays
            log.warning("the %s of a wake failed: %s", part, type(exc).__name__)
            got.cause = got.cause or f"{part}_unread"


def _said(row: GraphRow) -> str:
    """The words of a talk, picture or post as it stands at the clock."""
    image = row.image or {}
    text = " ".join(str(image[key]) for key in SEARCHABLE_SOURCES[row.source] if image.get(key))
    return _SPEAKER.sub("", text) if row.source == "graph_exchange" else text


def _ranked(
    groups: Iterable[Sequence[Sequence[GraphRow]]], keep: Callable[[GraphRow], bool],
) -> tuple[str, ...]:
    """The rows to keep, those first that most searches agree on."""
    # What one talk found by meaning and by words is joined first, so no talk outweighs the others.
    return fused(*(fused(*(
        Candidates(tuple(row.graph_id for row in rows if keep(row))) for rows in lists
    )) for lists in groups)).ids


async def _through(got: _Found, read: Any, notes: tuple[str, ...]) -> list[Sequence[GraphRow]]:
    """For each note what it cites and is about, the newest first."""
    links, ends = await read.edge_batch(notes, ("cites", "about"))
    if links.status != "ok":
        got.cause = got.cause or "notes_unread"
    ends |= await exchange_rows(read, tuple(
        key for key, row in ends.items() if row.source == "messages"))
    led = {note: {row.graph_id: row for link in links.values if link.edge.source == note
                  and (row := ends[link.edge.target]).source in _LED_TO} for note in notes}
    return [sorted(rows.values(), reverse=True, key=lambda row: (
        row.event_time or read._time.seed_end)) for rows in led.values()]


async def _load(read: Any, keys: tuple[str, ...], fan_out: int) -> tuple[RetrievedRow, ...]:
    """These rows but those written since this read began, which a later one may have found."""
    there = await read.open_rows(keys, projection="structure")
    if there.status == "unavailable" and not there.rows_withheld:
        raise RetrievalUnavailableError(there.cause)
    stand = dict.fromkeys((row.graph_id for row in there.values), 0)
    return await load_selected(read, stand, frozenset(), fan_out=fan_out)


async def _entities(
    read: Any, ranked: tuple[str, ...],
) -> tuple[tuple[RetrievedRow, tuple[str, ...]], ...]:
    """The first of these that are no person, the nearest with the names of their notes."""
    rows = {row.graph_id: row for row in await _load(read, ranked[:2 * MAX_ENTITIES], 1)}
    things = [row for key in ranked if (row := rows.get(key)) and isinstance(row.content, dict)
              and not row.content.get("no_member")][:MAX_ENTITIES]
    notes = [await notes_about(read, row.graph_id, NOTES_OF_EACH) if turn < WITH_NOTES else []
             for turn, row in enumerate(things)]
    called = {note.graph_id: _title(note, read._time.event_ceiling) for note in (
        await read.open_rows(tuple(chain.from_iterable(notes)))).values}
    return tuple((row, tuple(called[key] for key in keys if key in called))
                 for row, keys in zip(things, notes, strict=True))


def _title(note: GraphRow, at: datetime | None) -> str:
    """What a note was called at the clock, or how its text begins."""
    image = note.image or {}
    given = image.get("parts_checked_at")
    known = at is None or given is None or datetime.fromisoformat(str(given)) <= at
    return str((known and image.get("title")) or one_line(raw_text(note) or "")[:80])
