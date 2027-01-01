"""Find rows: the one loop that takes candidates in their order, admits them and gives the place of
each that is refused to the next. Nothing is picked, counted or cut before it is admitted."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.infra.sql.engine import DRIVER_FAULTS
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.query_engine import (
    LEXICAL_SCOPE_ROWS,
    LINKS_UNREAD,
    REVISIONS_UNREAD,
    GraphReadResult,
    GraphRow,
    GraphStop,
    ReadProjection,
)
from nora.memory.domain.retrieval import RetrievalUnavailableError

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead

#: The first candidates are as many as there are places and a few to spare, since each one opened
#: costs pages of the disk. Where too many of them are refused, ever larger batches follow.
SPARE, LARGER = 25, 251
GONE = ("hidden", "retired", "superseded", "merged", "tombstoned")

#: How many candidates have been asked for in all, and how many of them now. Of a statement with
#: several parts each part may end at the first, for none of them can give more.
TAKEN, SIZE = (sa.bindparam(name, type_=sa.Integer) for name in ("taken", "size"))

#: Candidates in their order, each with its id first: what gives the next so many after the first
#: so many. A statement and ids that are known are made into one.
Ordered = (sa.Select[Any] | sa.CompoundSelect[Any] | tuple[str, ...]
           | Callable[[int, int], Awaitable[Sequence[Any]]])


def stands(row: GraphRow) -> bool:
    return row.state not in GONE and not row.deleted_source


@dataclass(frozen=True, slots=True)
class Found(GraphReadResult[GraphRow]):
    #: The candidate that each of the values was, with whatever else the statement says of it.
    asked: tuple[Any, ...] = ()

    def of(self, group: str, places: int | None = None) -> tuple[GraphRow, ...]:
        return tuple(row for one, row in zip(self.asked, self.values, strict=True)
                     if one.group == group)[:places]


async def find(
    read: SqlGraphRead, rows: Ordered, places: int | None, *,
    keep: Callable[[GraphRow], bool] = stands, current: bool = False,
    within: int = LEXICAL_SCOPE_ROWS, projection: ReadProjection = "structure",
    phase: str = "find",
) -> Found:
    """The first `places` of `rows` that may be told here and that `keep` takes, as they stand now
    with `current`, and one more where there is one; without `places` all. It looks at no more than
    `within` that may be told, and says so where there are more, and what could not be read."""
    # Each `group` that the candidates name has the places for itself. Every `link` that one was
    # reached by, and every row that it `rests_on`, must be open too.
    found: dict[tuple[str, str], tuple[int, Any, GraphRow]] = {}
    taken, causes, on_page = Counter[str](), dict[str, None](), dict[str, None]()
    told, missed, started = set[str](), read._links_missed, monotonic()
    # A quarter of the time is left for loading what is found.
    limit = asyncio.timeout_at(read._deadline - read._budget.seconds / 4)

    # How many more of a group are looked for: one past the last place, or past the bound.
    def missing(group: str) -> int:
        return within + 1 - len(told) if places is None else places + 1 - taken[group]

    queue = _Queue(read, rows, missing, places)
    try:
        async with limit:
            while batch := await queue.take(len(told if places is None else found)):
                read.know_tables({
                    one[0]: one.source for _, one in batch if getattr(one, "source", None)})
                read.know_tables({
                    link: EDGE.name for _, one in batch for link in getattr(one, "link", ())})
                carried = await read._carried(tuple(dict.fromkeys(
                    key for _, one in batch for key in _held_by(one))))
                asked = [(at, one) for at, one in batch if carried.issuperset(_held_by(one))]
                opened = {row.graph_id: row for row, _ in await read._open(
                    tuple(dict.fromkeys(one[0] for _, one in asked)), projection)}
                here: list[tuple[int, Any, GraphRow]] = []
                for at, one in asked:
                    if (row := opened.get(one[0])) is None:
                        continue
                    # How much is refused or was taken back is told nobody, so it is not counted.
                    if not row.deleted_source:
                        told.add(row.graph_id)
                    if len(told) > within:
                        break
                    here.append((at, one, row))
                if current:
                    now, short = await read._resolve_from(
                        {row.graph_id: row for *_, row in here if not row.deleted_source}, False)
                    here = [(batch[-1][0], None, row) for row in now]
                    causes |= {REVISIONS_UNREAD: None} if short else {}
                if read._links_missed > missed:  # Of which is not told: each reads as absent.
                    causes[LINKS_UNREAD] = None
                for at, one, row in here:
                    group = _group(one)
                    if (places is not None and missing(group) < 1) or not keep(row) or (
                            group, row.graph_id) in found:
                        continue
                    if row.unavailable is not None:
                        causes[row.unavailable] = None
                        continue
                    found[group, row.graph_id] = at, one, row
                    taken[group] += 1
                    if taken[""] == places:
                        on_page = dict(causes)
                if places is not None and missing("") < 1:
                    causes = on_page  # Past the last place it is the next page's to name.
                    break
                if len(told) > within:
                    break
    except GraphReadError as exc:
        return Found("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, *DRIVER_FAULTS, TimeoutError) as exc:
        return Found("unavailable", cause=statement_failure(
            phase, exc, started, expired=limit.expired()))
    # What each group still missed was opened first, and may stand before what was found already.
    values = sorted(found.values(), key=lambda one: one[0])
    return Found(
        "partial" if causes else "ok", tuple(row for *_, row in values),
        GraphStop("range", "candidates") if len(told) > within and (
            places is None or missing("") > 0) else None,
        ", ".join(causes) or None, asked=tuple(one for _, one, _ in values))


def _group(candidate: Any) -> str:
    return getattr(candidate, "group", "")


def _held_by(candidate: Any) -> tuple[str, ...]:
    return (*getattr(candidate, "link", ()), *getattr(candidate, "rests_on", ()))


class _Queue:
    """The candidates in their order, as many at a time as are still missing and a few to spare."""

    def __init__(
        self, read: SqlGraphRead, rows: Ordered, missing: Callable[[str], int], places: int | None,
    ) -> None:
        if isinstance(rows, sa.SelectBase) and not rows._order_by_clauses:
            raise ValueError("what is asked for by its place needs an order")
        self._read, self._rows, self._missing, self._places = read, rows, missing, places
        # Which groups are still to come is known at the end alone, so all are asked for at once.
        self._of_groups = places is not None and isinstance(
            rows, sa.SelectBase) and "group" in rows.selected_columns
        self._waiting: list[tuple[int, Any]] = []
        self._asked, self._turn, self._ended = 0, 0, False

    async def take(self, found: int) -> list[tuple[int, Any]]:
        """The next ones with their places in the order, after those before gave `found`."""
        waiting = self._still_missing(self._waiting)
        while not waiting and not self._ended:
            waiting = self._still_missing(await self._ask(found))
        taken = self._first(waiting)
        gone = {at for at, _ in taken}
        self._waiting = [one for one in waiting if one[0] not in gone]
        return taken

    def _still_missing(self, those: list[tuple[int, Any]]) -> list[tuple[int, Any]]:
        return [one for one in those if self._missing(_group(one[1])) > 0]

    def _first(self, waiting: list[tuple[int, Any]]) -> list[tuple[int, Any]]:
        """Of each group what it misses; where much of it is refused, every time more."""
        at_once = max((self._places or 0) + SPARE, LARGER)
        held: dict[str, set[str]] = {
            _group(one) if self._of_groups else "": set() for _, one in waiting}
        spare = SPARE // max(len(held), 1)
        most = {group: (self._missing(group) + spare) * 4 ** self._turn for group in held}
        self._turn, taken = self._turn + 1, list[tuple[int, Any]]()
        for at, one in waiting:
            group = _group(one) if self._of_groups else ""
            if one[0] in held[group] or len(held[group]) < most[group]:
                held[group].add(one[0])
                taken.append((at, one))
        return taken[:at_once]

    async def _ask(self, found: int) -> list[tuple[int, Any]]:
        """The next page, as large as what is missing asks for."""
        # To ask for a candidate costs little and to open one much, so at first twice as many are
        # asked for as are missing, and then as many as the share of those before that was found.
        skip, missing = self._asked, self._missing("")
        size = LEXICAL_SCOPE_ROWS if self._of_groups else 2 * missing + SPARE if not skip else (
            min(max(missing * skip // max(found, 1), skip), 4 * skip) + SPARE)
        size = min(size, LEXICAL_SCOPE_ROWS + 1)
        if isinstance(self._rows, tuple):
            page: Sequence[Any] = [(key,) for key in self._rows[skip:skip + size]]
        elif isinstance(self._rows, sa.SelectBase):
            page = (await self._read._conn.execute(
                self._rows.offset(skip).limit(size), {TAKEN.key: skip + size})).all()
        else:
            page = await self._rows(skip, size)
        self._asked, self._ended = skip + len(page), len(page) < size
        return list(enumerate(page, skip))


def whole(found: GraphReadResult[GraphRow]) -> tuple[GraphRow, ...]:
    """Its rows, where it could be read at all."""
    if found.status == "unavailable":
        raise RetrievalUnavailableError(found.cause or "graph_read_unavailable")
    return found.values


@asynccontextmanager
async def apart(read: SqlGraphRead) -> AsyncIterator[None]:
    """What is read in here ends by itself where it is slow or fails, and what was read before
    stands. Whatever it could not read has to be raised."""
    # Postgres ends what is slow, for a statement that is cancelled from here loses its connection.
    left = read._deadline - asyncio.get_running_loop().time()
    before = sa.func.current_setting("statement_timeout")
    limit = sa.func.set_config("statement_timeout", sa.bindparam("to", type_=sa.Text), True)
    async with read._conn.begin_nested():
        was, _ = (await read._conn.execute(
            sa.select(before, limit), {"to": str(max(1, int(left * 500)))})).one()
        yield
        await read._conn.execute(sa.select(limit), {"to": was})
