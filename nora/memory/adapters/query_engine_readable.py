"""What of a table its readers may be shown, written for SQL here and nowhere else.

SQL cannot say all of Clearance. `perhaps_readable` keeps back nothing that Clearance permits: for
candidates, each asked about again. `surely_readable` lets through nothing that it refuses: for what
is computed from rows nobody opens. Whether a row was taken back is asked when it is opened.
"""

from collections.abc import Iterable, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, JSONPATH, array

from nora.domain.clearance import Clearance
from nora.domain.graph_registration import MAY_BE_WORDS
from nora.domain.lineage import ACQUAINTANCE, message
from nora.domain.lineage import said as words_in
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.graph_time_schema import row_key
from nora.infra.sql.mobility import current_build_id
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.retrieval import RetrievalScope

_JUDGED_APART = sa.cast(sa.literal(
    '$ ? (@.type() == "object" && exists(@.*) || '
    f'exists(@.** ? (@ == "{ACQUAINTANCE}")))'), JSONPATH)


def perhaps_readable(
    table: sa.Table, unit: str, clearance: Clearance | None, *, lineage: Any = None,
) -> tuple[sa.ColumnElement[bool], ...]:
    """The rows of `table` that `clearance` may open, and some that it refuses: for candidates, each
    of which is asked about again. Without one, for what shows nobody anything, those of the unit.
    `lineage` is what stands for the column where a row's own is not all."""
    if clearance is None:
        return _there(table, unit)
    return (*_there(table, unit), *_not_held_before(table, clearance),
            in_open_rooms(table, clearance, lineage))


def surely_readable(
    table: sa.Table, unit: str, clearance: Clearance | None,
) -> tuple[sa.ColumnElement[bool], ...]:
    """The rows of `table` that `clearance` opens for certain, and not all that it does: for what is
    computed from rows that nobody opens. Each was said in one place that is open or is told of
    here, and rests on nothing else."""
    if clearance is None:
        return _there(table, unit)
    c, source = table.c, sa.type_coerce(table.c.lineage, JSONB)
    words = clearance.told | clearance.here if clearance.told else clearance.told

    def one_of(stored: list[Any]) -> sa.ColumnElement[bool]:
        # Each is a list itself, which without the one dimension is taken for an array of arrays.
        return source == sa.any_(sa.literal(stored, ARRAY(JSONB, dimensions=1)))

    said, kept = ([[one(room).to_json()] for room in sorted(clearance.rooms)]
                  for one in (words_in, message))
    return (
        *_there(table, unit), *_not_held_before(table, clearance),
        # While nobody could look which lines are closed, none is open for certain.
        sa.false() if clearance.before.lines_unread else sa.true(),
        sa.or_(sa.and_(
            c.origin_room.in_(sorted(clearance.rooms)),
            one_of([{}, [], *said, *kept, *({"row": one} for one in (*said, *kept))]),
        ), sa.and_(
            _kind(table).in_(MAY_BE_WORDS), c.origin_room.in_(sorted(words)),
            one_of([[words_in(room).to_json()] for room in sorted(words)]))))


def item_lines(
    lines: sa.Table, unit: str, clearance: Clearance | None,
) -> tuple[sa.Label[Any], tuple[sa.ColumnElement[bool], ...]]:
    """The column `link` for lines that start from an item or a talk, and which are candidates.
    Code writes them with the item and names no source, which Clearance refuses from a room that is
    only told of. They tell no more than the item, so there the item alone is asked about."""
    e, told = lines.c, () if clearance is None else sorted(clearance.told - clearance.rooms)
    link = array([e.id])
    if clearance is None or not told:
        return link.label("link"), perhaps_readable(lines, unit, clearance)
    own = sa.and_(e.origin_room.in_(told), e.lineage == sa.literal({}, JSONB))
    taken_back = sa.func.nora_graph_revoked(unit, e.id, lines.name, e.id)
    return sa.case((own, sa.cast([], ARRAY(sa.Text))), else_=link).label("link"), (
        *_there(lines, unit), *_not_held_before(lines, clearance),
        sa.or_(in_open_rooms(lines, clearance), sa.and_(own, ~taken_back)))


def _not_held_before(
    table: sa.Table, clearance: Clearance,
) -> tuple[sa.ColumnElement[bool], ...]:
    held = clearance.before.records
    return (table.c.exposure != "operator",
            *((row_key(table) != sa.all_(sa.cast(sorted(held), ARRAY(sa.Text))),) if held else ()))


def _kind(table: sa.Table) -> Any:
    return table.c.table_name if table is GRAPH_SEARCH else sa.literal(table.name)


def in_open_rooms(
    table: sa.Table, clearance: Clearance, lineage: Any = None,
) -> sa.ColumnElement[bool]:
    """What an index by room can tell of `perhaps_readable`: the room is open, or is searched for
    telling alone and the row holds nothing but what may be told there."""
    rooms, told = _from(table, clearance.rooms), clearance.told
    if not told:
        return rooms
    sources = sa.type_coerce(table.c.lineage if lineage is None else lineage, JSONB)
    words = sources.contained_by(sa.cast([one.to_json() for one in clearance.tellable], JSONB))
    return sa.or_(rooms, sa.and_(
        _kind(table).in_(MAY_BE_WORDS), _from(table, clearance.rooms | told),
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
    """`perhaps_readable` for one open room after the other, and for what is from none: an index by
    room and time then gives each in order, and nothing sorts a room's history."""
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


def of_a_room(table: sa.Table) -> sa.ColumnElement[bool]:
    """Only what was said or done in some room, whichever it is. It opens nothing."""
    return table.c.origin_room.is_not(None)


def shared_documents(time: GraphReadTime, scope: RetrievalScope | None) -> sa.ColumnElement[bool]:
    """Only a live, explicitly shared destination may see the current document projection."""
    if scope is None or time.event_ceiling is not None or time.system_at is not None:
        return sa.false()
    return GRAPH_SEARCH.c.origin_room.in_(sorted(scope.document_rooms))
