"""Every history table a read at a clock shows a field from has its apply time measured."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.sql.elements import BinaryExpression, BindParameter
from sqlalchemy.sql.visitors import iterate

from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory.adapters.query_engine_rows import _live_rows
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.subject.sandbox_apply_time import APPLY_TIME_TABLES


def _history_read(element: object) -> str | None:
    """The table a `row_history.table_name = <value>` comparison reads, if it is one."""
    if not (isinstance(element, BinaryExpression) and isinstance(element.right, BindParameter)):
        return None
    left = element.left
    origin = getattr(getattr(left, "table", None), "element", getattr(left, "table", None))
    if getattr(left, "key", None) == "table_name" and origin is ROW_HISTORY:
        return str(element.right.value)
    return None


def _read_at_a_clock() -> set[str]:
    """History tables, other than each row's own, that its content read at a clock touches."""
    at = datetime(2026, 11, 1, tzinfo=UTC)
    tables = set()
    for source in (*ITEM_SOURCES, *AGGREGATE_FAMILIES):
        statement = _live_rows(source, "generated-unit", ("generated-id",), content=True,
                               event_ceiling=at)
        named = {element.name for element in iterate(statement) if isinstance(element, sa.Table)}
        named |= {table for element in iterate(statement) if (table := _history_read(element))}
        tables |= (named - {source}) & set(HISTORY_TABLES)
    return tables


def test_apply_times_cover_every_history_table_a_clock_read_shows():
    read = _read_at_a_clock()

    assert {"media_objects", "presence_derived_places"} <= read  # the reading, the stay label
    assert read <= set(APPLY_TIME_TABLES), read - set(APPLY_TIME_TABLES)
    assert set(APPLY_TIME_TABLES) <= set(HISTORY_TABLES)
