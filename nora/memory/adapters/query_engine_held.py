"""Versions of a row held at a past clock: proven by then, and not superseded by it."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.infra.sql.schema import ROW_HISTORY

#: The versions the row-history trigger wrote at the moment of the write. A
#: `backfill` version is `0068`'s reconstruction, dated at its row's birth or
#: last touch, never at when it was written.
CAPTURED_OPS = ("insert", "update")


def apply_time_bounds(table: str) -> tuple[sa.ScalarSelect[Any], sa.ScalarSelect[Any]]:
    """`table`'s earliest captured version and its latest backfill version."""
    history = ROW_HISTORY.alias("apply_time_history").c
    earliest = sa.select(sa.func.min(history.recorded_at)).where(
        history.table_name == table, history.op.in_(CAPTURED_OPS),
    ).correlate(None).scalar_subquery()
    latest_backfill = sa.select(sa.func.max(history.recorded_at)).where(
        history.table_name == table, history.op == "backfill",
    ).correlate(None).scalar_subquery()
    return earliest, latest_backfill


def apply_time(table: str) -> sa.ColumnElement[Any]:
    """A_t: from when `table`'s backfill versions prove a past read, or NULL.

    The earliest captured version bounds when `0068` ran; a backfill dated after
    it, or no captured version at all, leaves no bound."""
    earliest, latest_backfill = apply_time_bounds(table)
    return sa.case(
        (sa.or_(latest_backfill.is_(None), latest_backfill <= earliest), earliest),
    )


async def read_apply_time(
    conn: AsyncConnection, table: str,
) -> tuple[datetime | None, datetime | None]:
    """`table`'s apply time and its earliest captured version, either NULL."""
    earliest, _ = apply_time_bounds(table)
    at, first = (await conn.execute(sa.select(apply_time(table), earliest))).one()
    return at, first


def held_at(table: str, at: datetime, history_table: Any = ROW_HISTORY) -> sa.ColumnElement[bool]:
    """A version of `table` not superseded by `at` and proven by then; later writes never count.

    Proven: a trigger version by its own `recorded_at`, a backfill one by `apply_time`."""
    history = history_table.c
    return sa.and_(
        history.table_name == table,
        sa.or_(history.superseded_at.is_(None), history.superseded_at > at),
        sa.or_(
            sa.and_(history.op != "backfill", history.recorded_at <= at),
            sa.and_(history.op == "backfill", apply_time(table) <= at),
        ),
    )


@dataclass(frozen=True, slots=True)
class Held:
    """Versions held at a clock, given as joined columns; one not given is read per row.

    `row` is the row's own version, `place` a stay's place, `reading` a media item's
    `media_objects` version (a delete as NULL). A given column NULL means none held."""

    row: Any = None
    place: Any = None
    reading: Any = None


def held_join(table: str, key: Any, at: Any, name: str, *, reading: bool = False) -> Any:
    """`table`'s version held at `at` for `key`, as a lateral join (a reading keeps deletes);
    none while `at` is NULL, a live read."""
    history = ROW_HISTORY.alias(f"{name}_history")
    h = history.c
    image = sa.case((h.op != "delete", h.image)) if reading else h.image
    held = sa.select(image.label("image")).where(
        sa.cast(at, sa.DateTime(timezone=True)).is_not(None),
        held_at(table, at, history), h.row_key == key, *(() if reading else (h.op != "delete",)),
    ).order_by(h.recorded_at.desc(), h.id.desc()).limit(1)
    return held.lateral(name)


def _held_version(table: str, key: Any, at: datetime) -> sa.ScalarSelect[Any]:
    """`table`'s version `held_at` `at` for the row `key`, or NULL."""
    history = ROW_HISTORY.alias(f"held_{table}")
    h = history.c
    return sa.select(h.image).where(
        held_at(table, at, history), h.op != "delete", h.row_key == key,
    ).order_by(h.recorded_at.desc(), h.id.desc()).limit(1).correlate_except(
        history,
    ).scalar_subquery()


def _id_key(native: Any) -> Any:
    return sa.func.jsonb_build_object("id", native, type_=JSONB)


def named_at(live: Any, c: Any, at: datetime) -> Any:
    """An entity with the names it had at `at`, for names are added in place. One that a past pass
    wrote later than its own time has those it was made with, and one without a version its first
    name alone: it is the entity's time that says whether it was there."""
    history = ROW_HISTORY.alias("entity_names_history")
    h, then = history.c, held_at("entity", at, history)
    version = sa.select(h.image).where(
        h.table_name == "entity", h.op != "delete",
        h.row_key == sa.func.jsonb_build_object("id", c.id, "unit", c.unit, type_=JSONB),
        sa.or_(then, h.op.in_(("insert", "backfill"))),
    ).order_by(then.desc(), h.recorded_at, h.id).limit(1).correlate_except(history)
    names = version.scalar_subquery()
    return live.op("||")(sa.func.jsonb_build_object(
        "name", sa.func.coalesce(names.op("->")("name"), sa.func.to_jsonb(c.name)),
        "aliases", names.op("->")("aliases"), type_=JSONB))


#: A derived place's own values: what its writer derived, versioned with it. Its graph
#: placement (state, scope, identity) is registration, read from the live row.
PLACE_OWN_FIELDS = (
    "subject_id", "circle_id", "lat", "lng", "radius_m", "source_kind", "place_confidence",
    "label", "saved_place_id", "first_seen_ts", "last_seen_ts",
)


def place_span(image: Any) -> tuple[Any, Any]:
    """A place's span from its own first and last sighting in `image`."""
    first, last = (
        sa.func.to_timestamp(sa.cast(image.op("->>")(name), sa.BigInteger) / 1000.0)
        for name in ("first_seen_ts", "last_seen_ts")
    )
    return first, last


def held_place(live: Any, held: Any) -> Any:
    """`live` with the place's own values and span as `held`: registration stays live."""
    start, end = place_span(held)
    return live.op("||")(sa.func.jsonb_build_object(
        *(part for name in PLACE_OWN_FIELDS for part in (name, held.op("->")(name))),
        "occurred_at", start, "valid_from", start, "valid_to", end, type_=JSONB,
    ))


def place_at(table: Any, at: datetime | None) -> tuple[Any, dict[str, Any]]:
    """A derived place's from-clause and its kind, label, confidence and span: live, or as held
    at `at`, where a place with no version held then drops out."""
    c = table.c
    if at is None:
        names = ("source_kind", "label", "place_confidence", "valid_from", "valid_to")
        return table, {name: c[name] for name in names}
    held = held_join("presence_derived_places", _id_key(c.id), at, "held_place")
    image = held.c.image
    start, end = place_span(image)
    return table.join(held, sa.true()), {
        **{name: image.op("->>")(name) for name in ("source_kind", "label")},
        "place_confidence": sa.cast(image.op("->>")("place_confidence"), sa.Float),
        "valid_from": start,
        "valid_to": end,
    }


def _entity_has_successor(
    table: sa.Table, at: datetime | None = None,
) -> sa.ColumnElement[bool]:
    """Whether another entity replaced it or took it in, `at` a past clock by then."""
    newer = table.alias("entity_successor").c
    edge = EDGE.c
    since, joined = (sa.true() if at is None else c.asserted_at <= at for c in (newer, edge))
    return sa.or_(
        sa.exists(sa.select(1).where(
            newer.unit == table.c.unit, newer.replaces == table.c.id, since,
        ).correlate(table)),
        sa.exists(sa.select(1).where(
            edge.unit == table.c.unit, edge.src_id == table.c.id,
            edge.type == "merged_into", edge.state == "live", joined,
        ).correlate(table)),
    )
