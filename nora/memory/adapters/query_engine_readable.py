"""What of a table its readers may be shown, written for SQL here and nowhere else.

It is Clearance as far as the columns of a row can tell, so that a closed row takes no place. It may
let through what Clearance refuses, for each row found is asked about again, and it never keeps
back what Clearance permits. Whether a row was taken back is asked there, of every key it has.
"""

from collections.abc import Iterable, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH

from nora.domain.clearance import Clearance
from nora.domain.graph_registration import MAY_BE_WORDS
from nora.domain.lineage import ACQUAINTANCE
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.graph_time_schema import row_key
from nora.infra.sql.mobility import current_build_id
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.retrieval import RetrievalScope

_JUDGED_APART = sa.cast(sa.literal(
    '$ ? (@.type() == "object" && exists(@.*) || '
    f'exists(@.** ? (@ == "{ACQUAINTANCE}")))'), JSONPATH)


def readable(
    table: sa.Table, unit: str, clearance: Clearance | None, *, lineage: Any = None,
) -> tuple[sa.ColumnElement[bool], ...]:
    """The rows of `table` that `clearance` may open; without one, for what shows nobody
    anything, those of the unit. `lineage` is what stands for the column where a row's own is
    not all."""
    c = table.c
    if clearance is None:
        return _there(table, unit)
    held = clearance.before.records
    return (
        *_there(table, unit), c.exposure != "operator", in_open_rooms(table, clearance, lineage),
        *((row_key(table) != sa.all_(sa.cast(sorted(held), ARRAY(sa.Text))),) if held else ()))


def in_open_rooms(
    table: sa.Table, clearance: Clearance, lineage: Any = None,
) -> sa.ColumnElement[bool]:
    """What an index by room can tell of it: the room is open, or is searched for telling alone and
    the row holds nothing but what may be told there."""
    rooms, told = _from(table, clearance.rooms), clearance.told
    if not told:
        return rooms
    kind = table.c.table_name if table is GRAPH_SEARCH else sa.literal(table.name)
    sources = sa.type_coerce(table.c.lineage if lineage is None else lineage, JSONB)
    words = sources.contained_by(sa.cast([one.to_json() for one in clearance.tellable], JSONB))
    return sa.or_(rooms, sa.and_(
        kind.in_(MAY_BE_WORDS), _from(table, clearance.rooms | told),
        # What tells of an acquaintance, or has its sources by sections, Clearance alone judges.
        sa.or_(words, sa.func.jsonb_path_exists(sources, _JUDGED_APART))))


def _from(table: sa.Table, rooms: frozenset[str]) -> sa.ColumnElement[bool]:
    """From one of `rooms` or from none; an entity may only name its room."""
    c = table.c
    if table.name == "entity":
        return sa.true()
    here = sa.or_(c.origin_room.is_(None), c.origin_room.in_(sorted(rooms)))
    return here if table is not GRAPH_SEARCH else sa.and_(
        sa.or_(here, c.table_name == "entity"), c.lineage_room.in_(sorted(rooms | {""})))


def readable_by_room(
    table: sa.Table, unit: Any, rooms: Sequence[Any], roomless: bool,
) -> list[tuple[sa.ColumnElement[bool], ...]]:
    """The same for one open room after the other, and for what is from none: an index by room and
    time then gives each in order, and nothing sorts a room's history."""
    room, there = table.c.origin_room, _there(table, unit)
    return [*((*there, room == ref) for ref in rooms),
            *(((*there, room.is_(None)),) if roomless else ())]


def _there(table: sa.Table, unit: Any) -> tuple[sa.ColumnElement[bool], ...]:
    """A row of the unit; one of a build that is no longer current is none any more."""
    c = table.c
    return (c.unit == unit, *((c.build_id == current_build_id(),) if "build_id" in c else ()))


def of_table(table: sa.Table) -> sa.Label[str]:
    """The table of a candidate, told by its statement so that nobody has to look it up."""
    return sa.literal_column(f"'{table.name}'", sa.Text).label("source")


def of_rooms(
    table: sa.Table, rooms: Iterable[str], roomless: bool = False,
) -> sa.ColumnElement[bool]:
    """Only of the rooms that are asked for, and of none with `roomless`. It opens nothing."""
    here = table.c.origin_room.in_(sorted(rooms))
    return sa.or_(here, table.c.origin_room.is_(None)) if roomless else here


def shared_documents(time: GraphReadTime, scope: RetrievalScope | None) -> sa.ColumnElement[bool]:
    """Only a live, explicitly shared destination may see the current document projection."""
    if scope is None or time.event_ceiling is not None or time.system_at is not None:
        return sa.false()
    return GRAPH_SEARCH.c.origin_room.in_(sorted(scope.document_rooms))
