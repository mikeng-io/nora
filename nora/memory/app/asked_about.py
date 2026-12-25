"""A thread or a row a portal message was asked about, in the primary unit alone: what the member
authority shows its person, and for a turn also only what their portal room may show."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from typing import TypeVar

from nora.domain.api import Read, ReadOutcome
from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.domain.lineage import PORTAL, LiveRoom
from nora.memory.app.api_reads import now_utc
from nora.memory.app.holdings import HoldingReads, ShownHolding
from nora.memory.app.threads import ShownThread, ThreadReads
from nora.memory.domain.holdings import FORMS
from nora.memory.domain.query_engine import GraphQueryEngine, GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.domain.threads import parse_address

T = TypeVar("T")

#: What was said or shown: without its words there is nothing of it to ask about.
_WORDED_FORMS = frozenset({FORMS["messages"], FORMS["media_item"]})


class AskedAboutRows:
    def __init__(
        self,
        *,
        threads: ThreadReads,
        holdings: HoldingReads,
        primary_unit: Callable[[], str | None],
        graph: GraphQueryEngine,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._threads = threads
        self._holdings = holdings
        self._primary_unit = primary_unit
        self._graph = graph
        self._clock = clock

    async def names(
        self, viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]:
        """The sentence of each thread and the words of each row that `viewer` may see now, and
        with `room` only those that portal room may show."""
        unit = self._unit()
        said: dict[AboutReference, tuple[str, str | None]] = {}
        threads = tuple(ref.id for ref in about if ref.kind == "thread")
        rows = tuple(ref.id for ref in about if ref.kind == "row")
        if threads:
            named = _settled(await self._threads.name_threads(viewer, unit=unit, ids=threads))
            said |= {AboutReference("thread", key): (thread.graph_id, thread.text)
                     for key, thread in (named or {}).items()}
        if rows:
            found = _settled(await self._holdings.current_words(viewer, unit=unit, ids=rows))
            said |= {AboutReference("row", key): (row.id, row.names.title or row.text)
                     for key, row in (found or {}).items()}
        if room is not None:
            shown = await self._room_shows(viewer, room, unit, {key for key, _ in said.values()})
            said = {ref: held for ref, held in said.items() if held[0] in shown}
        return {ref: name for ref, (_, text) in said.items()
                if text and (name := short_name(text)) is not None}

    async def read(self, viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        """What it is for a turn in the portal room `room`, under both authorities."""
        unit = self._unit()
        found = await (self._thread if about.kind == "thread" else self._row)(
            viewer, unit, about.id)
        if found is None or found.graph_id is None:
            return None
        shown = await self._room_shows(viewer, room, unit, {found.graph_id})
        return found if found.graph_id in shown else None

    async def _thread(self, viewer: str, unit: str, address: str) -> AskedAbout | None:
        held = parse_address(address)
        if held is None or held[0] != unit:
            return None  # An affiliate unit's is shown on its page and never read here.
        shown = _settled(await self._threads.get_thread(viewer, thread_id=address))
        anchor = parse_address(shown.id) if shown is not None else None
        if shown is None or anchor is None or shown.text is None:
            return None
        return AskedAbout(text=shown.text, graph_id=anchor[1], at=shown.changed_at,
                          form=shown.kind, state=shown.state, due_at=shown.next_delivery_at,
                          owed_to=shown.owed_to, subjects=_subjects(shown, "situation"))

    async def _row(self, viewer: str, unit: str, key: str) -> AskedAbout | None:
        read = await self._holdings.current_words(viewer, unit=unit, ids=(key,))
        row = (_settled(read) or {}).get(key)
        if row is None and not read.complete:
            raise LookupError("a bound left the row unsettled")
        if row is None or not _askable(row):
            return None
        form = row.kind if row.kind == "intention" else row.form
        return AskedAbout(text=_said(row), graph_id=row.id, at=row.at, by=row.by, form=form,
                          state=row.state, due_at=row.due_at, owed_to=row.owed_to,
                          subjects=_subjects(row, "claim"))

    async def _room_shows(
        self, viewer: str, room: str, unit: str, ids: Collection[str],
    ) -> frozenset[str]:
        """Which of the rows `ids` the portal room `room` may show."""
        if not ids:
            return frozenset()
        # Who is in a portal room is its person alone, so what they were party to may show there.
        alone = LiveRoom(frozenset({viewer}))
        budget = GraphReadBudget(anchors=len(ids), candidates=len(ids), revision_hops=1, edges=1,
                                 rows=len(ids), seconds=5)
        async with self._graph.open_audience(
            ReadingRoom(PORTAL, room, live=alone, expected_unit=unit), frozenset(),
            GraphReadTime(self._clock()), budget,
        ) as read:
            opened = await read.open_rows(tuple(ids))
        if opened.status != "ok":
            raise LookupError("the portal room's graph is unavailable")
        return frozenset(row.graph_id for row in opened.values
                         if not (row.deleted_source or row.revoked))

    def _unit(self) -> str:
        if (unit := self._primary_unit()) is None:
            raise LookupError("no primary unit")
        return unit


def _said(row: ShownHolding) -> str | None:
    """A row's own words, as Nora keeps them; never those of a message it is only about."""
    own = row.kind in ("claim", "intention") or row.form in _WORDED_FORMS
    return (row.kept or row.text) if own else None


def _askable(row: ShownHolding) -> bool:
    """Whether a row says anything here: a direct room's words stay in it, so it has none."""
    return _said(row) is not None or (
        row.kind in ("item", "aggregate") and row.form not in _WORDED_FORMS)


def _subjects(shown: ShownHolding | ShownThread, kind: str) -> tuple[str, ...]:
    """Whom a belief is about, which is what a row of `kind` is here."""
    return tuple(person.id for person in shown.people) if shown.kind == kind else ()


def _settled(read: Read[T]) -> T | None:
    """What was read, None for what is not there, and an error for what could not be told."""
    if read.outcome is ReadOutcome.UNAVAILABLE:
        raise LookupError("a read of the graph is unavailable")
    return read.payload
