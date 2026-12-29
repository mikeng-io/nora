"""Admit and search a row at a replay clock as it stood then; count what the clock withholds.

`query_engine_rows.content_image` is the one image at the clock, for render and search.
Search reads it once per statement, as a set (`clock_search`), never per ranked candidate.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_SEARCH
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGES, METADATA, ROW_HISTORY
from nora.memory.adapters.query_engine_held import Held, held_join
from nora.memory.adapters.query_engine_rows import RowRoute, content_image, episode_open
from nora.memory.domain.clock_projection import clock_projection
from nora.memory.domain.registration import EPISODE_SOURCES, SEARCHABLE_SOURCES


def at_clock(
    key: str, route: RowRoute, image: Mapping[str, Any], time: datetime | None,
    ceiling: datetime | None,
) -> Mapping[str, Any] | None:
    """`image` as a read at `ceiling` admits it, or None when the clock hides it: an event
    after the clock, a row with no version held then, or an exchange whose cited messages
    changed after it. A span rollup still accruing then is marked unavailable."""
    if ceiling is None:
        return image
    if image.get("withheld_at_clock"):
        return None
    withheld = clock_projection()
    if (time is not None and time > ceiling) or image.get("changed_after_clock"):
        start = _instant(image.get("valid_from"))
        if withheld is not None and route.source == "graph_exchange" and (
            start is not None and start <= ceiling
        ):
            end = _instant(image.get("occurred_at"))
            spanning = end is not None and end > ceiling
            withheld.note("spanning_exchanges" if spanning else "changed_exchanges", (key,))
        return None
    if image.get("open_at_clock"):
        if withheld is not None:
            withheld.note("unavailable_spans", (key,))
        return {**image, "aggregate_unavailable": True}
    return image


def withheld_content(image: Mapping[str, Any]) -> str | None:
    """Which of `ROW_UNAVAILABLE` withholds the content of an admitted row, or None."""
    if not image.get("aggregate_unavailable"):
        return None
    return "aggregate_after_clock" if image.get("open_at_clock") else "aggregate_input_revoked"


def shown_assertion(asserted: datetime | None, ceiling: datetime | None) -> datetime | None:
    """A row's assertion time as a read at `ceiling` may show it: never one after the clock
    (a fold that wrote an episode when it closed, later)."""
    if ceiling is not None and asserted is not None and asserted > ceiling:
        return None
    return asserted


def _instant(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class ClockSearch:
    """The `graph_search` rows whose text a clock changes, with their text then, computed
    once for a statement: episodes, entities, media items and exchanges changed after the clock."""

    rows: Any

    def joined(self) -> Any:
        """`graph_search` with each row's clock state, NULL for a row the clock leaves alone."""
        return GRAPH_SEARCH.outerjoin(self.rows, self.rows.c.graph_id == GRAPH_SEARCH.c.graph_id)

    @property
    def text(self) -> Any:
        """A row's text at the clock, over `joined`; none for an exchange changed since."""
        return sa.case((self.rows.c.graph_id.is_(None), GRAPH_SEARCH.c.text),
                       else_=self.rows.c.text_at)

    @property
    def stands(self) -> sa.ColumnElement[bool]:
        """A row's stored vector stands at the clock: embedded from bytes, or from text equal
        byte for byte to its text then, of a row not still open then."""
        rows = self.rows.c
        return ~GRAPH_SEARCH.c.graph_id.in_(sa.select(rows.graph_id).where(~rows.stands))


def clock_search(
    unit: str, at: datetime, *,
    sources: tuple[str, ...] = (
        *sorted(EPISODE_SOURCES), "entity", "media_item", "graph_exchange"),
) -> ClockSearch:
    """The clock state of `unit`'s `graph_search` rows at `at`, as one materialized set."""
    parts = [
        _changed_exchanges(unit, at) if source == "graph_exchange"
        else _source_rows(source, unit, at)
        for source in sources
    ]
    rows = (parts[0] if len(parts) == 1 else sa.union_all(*parts)).cte("clock_search_rows")
    return ClockSearch(rows.prefix_with("MATERIALIZED", dialect="postgresql"))


def join_held_episode(source: str, table: Any, joined: Any, at: datetime) -> tuple[Any, Held]:
    """Join the held episode and its place once so clock expressions can reuse them."""
    key = sa.func.jsonb_build_object("id", table.c.id, type_=JSONB)
    own = held_join(source, key, at, f"clock_held_{source}")
    joined = joined.outerjoin(own, sa.true())
    if source != "presence_stays":
        return joined, Held(row=own.c.image)
    key = sa.func.jsonb_build_object("id", own.c.image["place_id"], type_=JSONB)
    place = held_join("presence_derived_places", key, at, "clock_held_place")
    return joined.outerjoin(place, sa.true()), Held(own.c.image, place.c.image)


def _source_rows(source: str, unit: str, at: datetime) -> sa.Select[Any]:
    table = METADATA.tables[source].alias(f"clock_{source}")
    indexed = GRAPH_SEARCH.alias(f"clock_indexed_{source}")
    c, s = table.c, indexed.c
    key = c.graph_id if "graph_id" in c else c.id
    joined, held = table.join(indexed, sa.and_(s.unit == c.unit, s.graph_id == key)), Held()
    if source == "media_item":
        sha = sa.func.jsonb_build_object("sha256", c.sha256, type_=JSONB)
        reading = held_join("media_objects", sha, at, "clock_reading", reading=True)
        joined, held = joined.outerjoin(reading, sa.true()), Held(reading=reading.c.image)
    elif source in EPISODE_SOURCES:
        joined, held = join_held_episode(source, table, joined, at)
    fields = sa.cast(sa.literal(list(SEARCHABLE_SOURCES[source]), ARRAY(sa.Text)),
                     ARRAY(sa.Text))
    text = sa.func.nora_graph_search_text(content_image(source, table, c.unit, at, held), fields)
    if source == "media_item":
        text = sa.func.coalesce(text, "")
    still_open = (episode_open(source, c, at, held) if source in EPISODE_SOURCES
                  else sa.false())
    stands = sa.or_(
        s.embed_input.is_not_distinct_from("bytes"),
        sa.and_(~still_open, text.is_not_distinct_from(s.text)),
    )
    return sa.select(
        s.graph_id, text.label("text_at"), stands.label("stands"), still_open.label("still_open"),
    ).select_from(joined).where(
        c.unit == unit, s.table_name == source,
        sa.func.coalesce(s.occurred_at, s.asserted_at) <= at,
        *((_named_since(c, at),) if source == "entity" else ()),
        *((c.build_id == current_build_id(),) if "build_id" in c else ()),
    )


def _named_since(c: Any, at: datetime) -> sa.ColumnElement[bool]:
    """Whether an entity was written again after `at`: only then its names may be others now."""
    h = ROW_HISTORY.alias("clock_entity_history").c
    return sa.exists(sa.select(1).where(
        h.table_name == "entity", h.op == "update", h.recorded_at > at,
        h.row_key == sa.func.jsonb_build_object("id", c.id, "unit", c.unit, type_=JSONB)))


def _changed_exchanges(unit: str, at: datetime) -> sa.Select[Any]:
    """Exchanges asserted, or citing a message edited or deleted, after `at`: no text then."""
    at_ms = int(at.timestamp() * 1000)
    touched = sa.union_all(*(
        sa.select(t.c.message_id).where(t.c.ts > at_ms) for t in (MESSAGE_DELETE, MESSAGE_EDIT)
    )).subquery("clock_touched")
    e, m = EDGE.c, MESSAGES.c
    cited = sa.select(e.src_id).select_from(
        EDGE.join(MESSAGES, sa.and_(m.unit == e.unit, m.graph_id == e.dst_id))
        .join(touched, touched.c.message_id == m.id),
    ).where(e.unit == unit, e.type == "cites")
    s = GRAPH_SEARCH.alias("clock_exchanges").c
    return sa.select(
        s.graph_id, sa.cast(sa.null(), sa.Text).label("text_at"), sa.false().label("stands"),
        sa.false().label("still_open"),
    ).where(
        s.unit == unit, s.table_name == "graph_exchange",
        sa.or_(s.asserted_at > at, s.graph_id.in_(cited)),
    )
