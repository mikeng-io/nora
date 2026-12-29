"""What a wake finds: each talk, picture and post that came in asks for its like, by meaning and by
words, and the notes this brings lead on to what they cite and to the entities they are about."""

import asyncio
import logging
import re
from collections.abc import Callable, Iterable, Sequence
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
from nora.memory.adapters.query_engine_matches import exchange_rows, notes_about
from nora.memory.adapters.query_engine_search import stored_vector
from nora.memory.app.member_reads import raw_text
from nora.memory.app.retrieval import fused
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, GraphRow, SeedWindow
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
#: How many of the nearest notes lead on, how many entities are shown, and notes of each.
LEADING_NOTES, MAX_ENTITIES, NOTES_OF_EACH = 8, 12, 3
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
        # A third of the time is for following and loading what was found.
        asking_until = until - (until - loop.time()) / 3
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
            for graph_id in asked:
                if loop.time() >= asking_until:
                    got.cause = got.cause or "questions_time"
                    break
                vector = await stored_vector(
                    read._conn, read.unit, time, self._model, graph_id)
                if vector is None:
                    got.cause = got.cause or "question_without_vector"
                    continue
                near = await read.vector(vector, self._model)
                if near.status == "unavailable":
                    got.cause = got.cause or "questions_unread"
                asked[graph_id].append(near.values)
            await self._by_words(got, asked, opening, asking_until, (
                await read.open_rows(tuple(asked))).values)
            leading = _ranked(asked.values(), lambda row: row.kind in ("claim", "intention"))
            got.part = "notes"
            groups = [*asked.values(), await _through(got, read, leading[:LEADING_NOTES])]
            ranked = _ranked(
                groups, lambda row: row.kind != "entity" and row.graph_id not in known)
            got.rows = tuple(row for row in await load_selected(
                read, dict.fromkeys(ranked[:places], 0), frozenset(), fan_out=bounds.fan_out,
            ) if row.unavailable is None)
            got.part = "entities"
            got.entities = await _entities(read, _ranked(
                groups, lambda row: row.kind == "entity" and row.pointer is None))

    async def _by_words(
        self, got: _Found, asked: dict[str, list[Sequence[GraphRow]]], opening: Any, until: float,
        rows: Sequence[GraphRow],
    ) -> None:
        # In a read of its own: a statement that is stopped takes its connection along.
        try:
            async with asyncio.timeout_at(until), self._engine.open_audience(*opening) as read:
                for row in rows:
                    if said := _said(row):
                        near = await read.lexical(said, titles=self._titles)
                        if near.status == "unavailable":
                            got.cause = got.cause or "words_unread"
                        asked[row.graph_id].append(near.values)
        except TimeoutError:
            got.cause = got.cause or "words_time"
        except Exception as exc:  # noqa: BLE001 - the meaning still answers
            log.warning("the words of a wake failed: %s", type(exc).__name__)
            got.cause = got.cause or "words_unread"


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


async def _entities(
    read: Any, ranked: tuple[str, ...],
) -> tuple[tuple[RetrievedRow, tuple[str, ...]], ...]:
    """The first of these that are no person, each with what its newest notes are called."""
    rows = {row.graph_id: row for row in await load_selected(
        read, dict.fromkeys(ranked[:2 * MAX_ENTITIES], 0), frozenset(), fan_out=1)}
    things = [row for key in ranked if (row := rows.get(key)) and isinstance(row.content, dict)
              and not row.content.get("no_member")][:MAX_ENTITIES]
    notes = [await notes_about(read, row.graph_id, NOTES_OF_EACH) for row in things]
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
