"""Find rows: the one loop that takes candidates in their order, admits them and gives the place of
each that is refused to the next. Nothing is picked, counted or cut before it is admitted."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from itertools import batched
from time import monotonic
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.infra.sql.engine import DRIVER_FAULTS
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_edges import advance_revisions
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

#: A list is first asked for as many as it has places and a few to spare, since each that is opened
#: costs pages of the disk. Of a longer one so many are opened together, or as many as its places.
SPARE, LARGER = 25, 251
GONE = ("hidden", "retired", "superseded", "merged", "tombstoned")

#: How many candidates have been asked for in all, and how many of them now. Of a statement with
#: several parts each part may end at the first, for none of them can give more.
TAKEN, SIZE = (sa.bindparam(name, type_=sa.Integer) for name in ("taken", "size"))

#: Candidates in their order, each with its id first: a statement, ids that are known, or what gives
#: the next so many after the first so many.
Ordered = (sa.Select[Any] | sa.CompoundSelect[Any] | tuple[str, ...]
           | Callable[[int, int], Awaitable[Sequence[Any]]])
_T = TypeVar("_T")


def stands(row: GraphRow) -> bool:
    return row.state not in GONE and not row.deleted_source


class Hit(NamedTuple):
    """A row that was found, and the candidate it was, with whatever the statement says of it."""

    asked: Any
    row: GraphRow


def rows_of(hits: Sequence[Hit]) -> tuple[GraphRow, ...]:
    return tuple(hit.row for hit in hits)


@dataclass(frozen=True, slots=True)
class Found:
    """What was found. Each way to it says what becomes of a part that could not be read."""

    _ended: GraphReadResult[Hit]

    @property
    def stop(self) -> GraphStop | None:
        return self._ended.stop

    def answer(self) -> GraphReadResult[GraphRow]:
        """The rows, with how the search for them ended."""
        return self.making(rows_of)

    def making(
        self, made: Callable[[tuple[Hit, ...]], tuple[_T, ...]],
    ) -> GraphReadResult[_T]:
        """What is made of the rows, with how the search for them ended."""
        return self._ended.carrying(made(self._ended.values))

    def complete(self) -> tuple[Hit, ...]:
        """All of them. Where a part could not be read, this raises."""
        if self._ended.cause is not None:
            raise RetrievalUnavailableError(self._ended.cause)
        return self._ended.values

    def but_unread(self) -> tuple[Hit, ...]:
        """Without single rows that could not be read, for a reader whose own answer says that the
        read left some out (`left_out`). Where none could be looked for, this raises."""
        return unless_unavailable(self._ended)


async def find(
    read: SqlGraphRead, rows: Ordered, places: int | None, *,
    keep: Callable[[GraphRow], bool] = stands, current: bool = False,
    within: int = LEXICAL_SCOPE_ROWS, projection: ReadProjection = "structure",
    phase: str = "find",
) -> Found:
    """The first `places` of `rows` that may be told here and that `keep` takes, and one more where
    there is one; without `places` all. It looks at no more than `within` that may be told, and
    says where there are more and what could not be read. `current` gives each as it stands now."""
    started = monotonic()
    grouped = isinstance(rows, sa.SelectBase) and "group" in rows.selected_columns
    lists = defaultdict[str, _List](lambda: _List(places, within, keep))
    skip, size = 0, (within if places is None else places) + 1 + (0 if grouped else SPARE)
    together = min(LARGER, read._budget.rows) if projection == "content" else max(
        (places or 0) + 1 + SPARE, LARGER)
    going: list[str] | None = None
    limit = asyncio.timeout_at(read.ends_at)
    try:
        async with limit:
            # Each list is asked for the same next few, and how far it has come is its own alone.
            while going is None or going:
                size = min(size, LEXICAL_SCOPE_ROWS + 1)
                page = await _page(read, rows, skip, size, going if grouped else None)
                for part in batched(page, together):
                    wanted = [(at, one) for at, one in part if lists[_group(one)].open]
                    seen = await _look(read, [one for _, one in wanted], projection, current)
                    for (at, one), what in zip(wanted, seen, strict=True):
                        lists[_group(one)].take(at, one, what)
                given = Counter(_group(one) for _, one in page)
                going = [name for name, many in given.items() if many == size and lists[name].open]
                skip, size = skip + size, skip + size
    except GraphReadError as exc:
        return Found(GraphReadResult("unavailable", cause=str(exc)))
    except (sa.exc.SQLAlchemyError, *DRIVER_FAULTS, TimeoutError) as exc:
        return Found(GraphReadResult("unavailable", cause=statement_failure(
            phase, exc, started, expired=limit.expired())))
    causes = dict.fromkeys(cause for one in lists.values() for cause in one.unread.values())
    return Found(GraphReadResult(
        "partial" if causes else "ok",
        tuple(hit for _, hit in sorted(
            (hit for one in lists.values() for hit in one.found.values()), key=lambda hit: hit[0])),
        GraphStop("range", "candidates") if any(one.stopped for one in lists.values()) else None,
        ", ".join(causes) or None))


class _Seen(NamedTuple):
    """What is to be had of a candidate: nothing at all, where it is refused."""

    #: The row itself, and what stands in its place now.
    row: GraphRow | None = None
    now: GraphRow | None = None
    #: Why nobody can say whether it may be told, or how it stands now.
    unread: str | None = None


@dataclass(slots=True)
class _List:
    """How far one list has come. It knows of no other, and its candidates come in their order."""

    places: int | None
    within: int
    keep: Callable[[GraphRow], bool]
    found: dict[tuple[str, str], tuple[int, Hit]] = field(default_factory=dict)
    unread: dict[tuple[str, str], str] = field(default_factory=dict)
    open: bool = True
    stopped: bool = False
    _told: set[str] = field(default_factory=set)
    _on_page: dict[tuple[str, str], str] = field(default_factory=dict)

    def take(self, at: int, one: Any, seen: _Seen) -> None:
        if not self.open:
            return
        # How much is refused or was taken back is told nobody, so it is not counted.
        if seen.row is not None and not seen.row.deleted_source:
            self._told.add(seen.row.graph_id)
        if len(self._told) > self.within:
            self.open, self.stopped = False, True
            return
        # What it was found for: one row may be found for several.
        row, unread, of = seen.now, seen.unread, getattr(one, "of", "")
        if row is not None:
            if (row.graph_id, of) in self.found or not self.keep(row):
                return
            unread = row.unavailable
        if unread is not None:
            self.unread.setdefault((one[0], of), unread)
        elif row is not None:
            self.found[row.graph_id, of] = at, Hit(one, row)
            self.unread.pop((one[0], of), None)  # It was found another way.
            if len(self.found) == self.places:
                self._on_page = dict(self.unread)
            elif self.places is not None and len(self.found) > self.places:
                # Past the last place it is the next page's to name.
                self.open, self.unread = False, self._on_page


async def _look(
    read: SqlGraphRead, those: list[Any], projection: ReadProjection, current: bool,
) -> list[_Seen]:
    """What is to be had of each of `those`, with all that it was reached by."""
    read.know_tables({one[0]: one.source for one in those if getattr(one, "source", None)})
    read.know_tables({link: EDGE.name for one in those for link in getattr(one, "link", ())})
    with read.unsure() as unsure:
        held, opened = await read._open_by(
            tuple(dict.fromkeys(key for one in those for key in _held_by(one))),
            tuple(dict.fromkeys(one[0] for one in those)), projection)
    missing = [{*_held_by(one)} - held for one in those]
    rows = {row.graph_id: row for row, _ in opened}
    now, later = rows, set[str]()
    if current:
        with read.unsure() as later:
            now, _ = await advance_revisions(
                read, {key: row for key, row in rows.items() if not row.deleted_source})

    def seen(key: str, lost: set[str]) -> _Seen:
        row = rows.get(key)
        # One that is closed whatever nobody could look at is simply closed, and leaves no trace.
        if not lost <= unsure or (row is None and key not in unsure):
            return _Seen()
        if lost or row is None:
            return _Seen(unread=LINKS_UNREAD)
        if not current or row.deleted_source:
            return _Seen(row, None if current else row)
        if (head := now.get(key)) is None:
            return _Seen(row, unread=REVISIONS_UNREAD)
        if head.state == "superseded" and later:
            return _Seen(row, unread=LINKS_UNREAD)
        return _Seen(row, None if head.state in ("ended", *GONE) else head)

    return [seen(one[0], lost) for one, lost in zip(those, missing, strict=True)]


def _group(candidate: Any) -> str:
    """The list it is of. Each has the places and the bound for itself."""
    return getattr(candidate, "group", "")


def _held_by(candidate: Any) -> tuple[str, ...]:
    """The links it was reached by, and other rows it stands on: each must be open too."""
    return (*getattr(candidate, "link", ()), *getattr(candidate, "rests_on", ()))


async def _page(
    read: SqlGraphRead, rows: Ordered, skip: int, size: int, groups: list[str] | None,
) -> list[tuple[int, Any]]:
    """The `size` candidates after the first `skip`, or so many of each of `groups`."""
    read.may_begin()
    if isinstance(rows, tuple):
        return list(enumerate(((key,) for key in rows[skip:skip + size]), skip))
    if not isinstance(rows, sa.SelectBase):
        return list(enumerate(await rows(skip, size), skip))
    asked = {TAKEN.key: skip + size}
    if "group" not in rows.selected_columns:
        ordered = rows.order_by(*_own_key(rows)).offset(skip).limit(size)
        return list(enumerate(await read._conn.execute(ordered, asked), skip))
    order = [*rows._order_by_clauses, *_own_key(rows)]
    number, group = sa.func.row_number(), _bare(rows.selected_columns["group"])
    numbered = rows.order_by(None).add_columns(
        number.over(order_by=order).label("among_all"),
        number.over(partition_by=group, order_by=order).label("in_group"),
    ).subquery("numbered")
    those = sa.select(numbered).where(
        numbered.c.in_group > skip, numbered.c.in_group <= skip + size,
        *(() if groups is None else (numbered.c.group.in_(groups),))).order_by(numbered.c.among_all)
    return [(one.among_all, one) for one in await read._conn.execute(those, asked)]


def _own_key(rows: sa.Select[Any] | sa.CompoundSelect[Any]) -> list[Any]:
    """What ends each order, so that no two candidates change places between two pages."""
    if not rows._order_by_clauses:
        raise ValueError("what is asked for by its place needs an order")
    said = rows.selected_columns
    own = [said[0], *(said[name] for name in ("group", "of", "link", "rests_on") if name in said)]
    # What is put together of several parts knows its columns by their names alone.
    return [sa.column(one.key) if isinstance(rows, sa.CompoundSelect) else _bare(one)
            for one in own]


def _bare(column: Any) -> Any:
    return column.element if isinstance(column, sa.Label) else column


def unless_unavailable(result: GraphReadResult[_T]) -> tuple[_T, ...]:
    """What was read, where anything could be: none at all is not the same as none there."""
    if result.status == "unavailable":
        raise RetrievalUnavailableError(result.cause or "graph_read_unavailable")
    return result.values


@asynccontextmanager
async def apart(read: SqlGraphRead) -> AsyncIterator[None]:
    """What is read in here ends by itself where it is slow or fails, and what was read before
    stands. Whatever it could not read has to be raised."""
    # Postgres alone ends what is slow: one cancelled from here loses its connection. Nothing begins
    # in the second half of the time, and nothing lasts longer than a half of it.
    now = asyncio.get_running_loop().time()
    left = read._deadline - read._budget.seconds / 4 - now
    if left <= 0:
        raise TimeoutError
    before = sa.func.current_setting("statement_timeout")
    limit = sa.func.set_config("statement_timeout", sa.bindparam("to", type_=sa.Text), True)
    async with read._conn.begin_nested():
        was, _ = (await read._conn.execute(
            sa.select(before, limit), {"to": str(max(1, int(left * 500)))})).one()
        with read.beginning_by(now + left / 2):
            yield
        await read._conn.execute(sa.select(limit), {"to": was})
