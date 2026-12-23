"""A thread or a row a portal message was asked about, in the primary unit alone: what the member
authority shows its person, and for a turn also only what their portal room may show."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import TypeVar

from nora.domain.api import Read, ReadOutcome
from nora.domain.asked_about import AboutReference, AskedAbout, short_name
from nora.domain.lineage import PORTAL, LiveRoom
from nora.memory.app.api_reads import now_utc
from nora.memory.app.holdings import HoldingReads, ShownHolding
from nora.memory.app.threads import ThreadReads
from nora.memory.domain.holdings import FORMS
from nora.memory.domain.query_engine import GraphQueryEngine, GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.domain.threads import parse_address

T = TypeVar("T")

_ROOM_BUDGET = GraphReadBudget(anchors=1, candidates=1, revision_hops=1, edges=1, rows=1, seconds=5)
#: What was said or shown: without words it was removed or withheld, so it cannot be asked about.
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
        self, viewer: str, about: frozenset[AboutReference],
    ) -> Mapping[AboutReference, str]:
        """The sentence of each thread and the words of each row that `viewer` may see now."""
        unit = self._unit()
        said: dict[AboutReference, str | None] = {}
        threads = tuple(ref.id for ref in about if ref.kind == "thread")
        rows = tuple(ref.id for ref in about if ref.kind == "row")
        if threads:
            texts = _settled(await self._threads.name_threads(viewer, unit=unit, ids=threads))
            said |= {AboutReference("thread", key): text for key, text in (texts or {}).items()}
        if rows:
            found = _settled(await self._holdings.current_words(viewer, unit=unit, ids=rows))
            said |= {AboutReference("row", key): row.text for key, row in (found or {}).items()}
        return {ref: name for ref, text in said.items()
                if text and (name := short_name(text)) is not None}

    async def read(self, viewer: str, room: str, about: AboutReference) -> AskedAbout | None:
        """What it is for a turn in the portal room `room`, under both authorities."""
        unit = self._unit()
        found = await (self._thread if about.kind == "thread" else self._row)(
            viewer, unit, about.id)
        if found is None or not await self._room_shows(viewer, room, unit, found.graph_id):
            return None
        return found

    async def _thread(self, viewer: str, unit: str, address: str) -> AskedAbout | None:
        held = parse_address(address)
        if held is None or held[0] != unit:
            return None  # An affiliate unit's is shown on its page and never read here.
        shown = _settled(await self._threads.get_thread(viewer, thread_id=address))
        anchor = parse_address(shown.id) if shown is not None else None
        if shown is None or anchor is None or shown.text is None:
            return None
        return AskedAbout(text=shown.text, graph_id=anchor[1], at=shown.changed_at,
                          form=shown.kind, state=shown.state, due_at=shown.next_delivery_at)

    async def _row(self, viewer: str, unit: str, key: str) -> AskedAbout | None:
        found = _settled(await self._holdings.current_words(viewer, unit=unit, ids=(key,)))
        row = (found or {}).get(key)
        if row is None or not _askable(row):
            return None
        form = row.kind if row.kind == "intention" else row.form
        return AskedAbout(text=row.text, graph_id=row.id, at=row.at, by=row.by, form=form,
                          state=row.state, due_at=row.due_at)

    async def _room_shows(
        self, viewer: str, room: str, unit: str, graph_id: str | None,
    ) -> bool:
        # Who is in a portal room is its person alone, so what they were party to may show there.
        alone = LiveRoom(frozenset({viewer}))
        if graph_id is None:
            return False
        async with self._graph.open_audience(
            ReadingRoom(PORTAL, room, live=alone, expected_unit=unit), frozenset(),
            GraphReadTime(self._clock()), _ROOM_BUDGET,
        ) as read:
            opened = await read.open_rows((graph_id,))
        if opened.status != "ok":
            raise LookupError("the portal room's graph is unavailable")
        return any(not (row.deleted_source or row.revoked) for row in opened.values)

    def _unit(self) -> str:
        if (unit := self._primary_unit()) is None:
            raise LookupError("no primary unit")
        return unit


def _askable(row: ShownHolding) -> bool:
    """Whether a row says anything here: a direct room's words stay in it, so it has none."""
    return row.text is not None or (
        row.kind in ("item", "aggregate") and row.form not in _WORDED_FORMS)


def _settled(read: Read[T]) -> T | None:
    """What was read, None for what is not there, and an error for what could not be told."""
    if read.outcome is ReadOutcome.UNAVAILABLE:
        raise LookupError("a read of the graph is unavailable")
    return read.payload
