"""Routes and selected row versions for keyed graph operations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.mobility import DWELL_CAP_MS
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import visible_media, visible_message_parent
from nora.infra.sql.history import APPEND_ONLY, HISTORY_TABLES
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import (
    MEDIA_OBJECTS,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGES,
    METADATA,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    ROW_HISTORY,
    SOCIAL_PERCEPTION,
)
from nora.infra.sql.social_item_writes import current_place, social_item_hidden
from nora.memory.domain.graph import Kind
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.registration import (
    AGGREGATE_FAMILIES,
    EPISODE_SOURCES,
    ITEM_SOURCES,
)

_KIND_TABLES = ("entity", "claim", "intention", "edge")
ROUTE_UNIT = sa.bindparam("graph_route_unit", type_=sa.Text())
#: True under a replay ceiling, where a touch is judged without its parent's hide.
ROUTE_REPLAY = sa.bindparam("graph_route_replay", False, type_=sa.Boolean())
#: The replay clock, NULL live: what changed after it is withheld (`clock_*` below).
ROUTE_CLOCK = sa.bindparam("graph_route_clock", None, type_=sa.DateTime(timezone=True))
_PLANES = (
    "unit",
    "kind",
    "state",
    "occurred_at",
    "asserted_at",
    "valid_to",
    "replaces",
    "exposure",
    "origin_room",
    "lineage",
    "identities",
    "excluded_identities",
)
_EXTRA_SCOPE = {
    "messages": ("conversation_type", "hidden_at", "id"),
    "graph_exchange": ("valid_from",),
    "media_item": ("message_id", "sha256", "media_type", "filename", "role"),
    "social_item": ("person",),
    "presence_event": ("subject_id", "event"),
    "edge": ("src_id", "dst_id", "type"),
    "entity": ("pointer_kind", "pointer_ref"),
}


class GraphReadError(Exception):
    """A required graph fact or its route cannot be established."""


@dataclass(frozen=True, slots=True)
class RowRoute:
    graph_id: str
    source: str
    kind: Kind
    tombstoned: bool
    revoked: bool
    occurred_at: datetime | None
    content_hash: str | None = None


def _check_source(source: str | None, kind: str) -> str:
    if source is None:
        raise GraphReadError("registry_route_unavailable")
    if kind == "item" and source in ITEM_SOURCES:
        return source
    if kind == "aggregate" and source in AGGREGATE_FAMILIES:
        return source
    if source in _KIND_TABLES and source == kind:
        return source
    raise GraphReadError("registry_route_unavailable")


def _as_of(at: datetime, source: str, unit: str, ids: Iterable[str]) -> sa.Select[Any]:
    history = ROW_HISTORY.c
    image = history.image
    # These literals match the expression keys in idx_q_history_graph_at.
    unit_key = image.op("->>")(sa.literal_column("'unit'"))
    id_key = sa.func.coalesce(
        image.op("->>")(sa.literal_column("'graph_id'")),
        image.op("->>")(sa.literal_column("'id'")),
    )
    return sa.select(id_key.label("graph_id"), image, history.op).where(
        history.table_name == source,
        unit_key == unit,
        id_key.in_(tuple(ids)),
        history.recorded_at <= at,
        sa.or_(history.superseded_at.is_(None), history.superseded_at > at),
    )


async def _require_history_index(conn: AsyncConnection) -> None:
    index_ready = await conn.scalar(
        sa.text("""
        SELECT indisvalid AND indisready FROM pg_index
        WHERE indexrelid = to_regclass('idx_q_history_graph_at')
    """)
    )
    if index_ready is not True:
        raise GraphReadError("history_index_unavailable")


async def read_routes(
    conn: AsyncConnection,
    unit: str,
    ids: tuple[str, ...],
    time: GraphReadTime,
) -> dict[str, RowRoute]:
    if not ids:
        return {}
    r = REGISTRY.c
    revoked = sa.func.nora_graph_revoked(r.unit, r.id).label("revoked")
    current = sa.select(
        r.id, r.table_name, r.kind, r.state, r.occurred_at, r.content_hash, revoked,
    ).where(
        r.unit == unit,
        r.id.in_(ids),
    )
    if time.system_at is not None:
        await _require_history_index(conn)
        past = _as_of(time.system_at, "registry", unit, ids).subquery()
        # Routes assigned in the backfill describe immutable identity. A live
        # route can fill an old image only after history proves the ID existed.
        history = ROW_HISTORY.c
        first_version_after_cut = sa.exists(
            sa.select(1).where(
                history.table_name == "registry",
                history.image.op("->>")(sa.literal_column("'unit'")) == unit,
                sa.func.coalesce(
                    history.image.op("->>")(sa.literal_column("'graph_id'")),
                    history.image.op("->>")(sa.literal_column("'id'")),
                )
                == r.id,
                history.op == "insert",
                history.recorded_at > time.system_at,
            )
        )
        current = current.add_columns(
            past.c.image.label("held"),
            first_version_after_cut.label("created_later"),
        ).outerjoin(past, (r.id == past.c.graph_id) & (past.c.op != "delete"))
    routes = {}
    for row in (await conn.execute(current)).mappings():
        held = row.get("held")
        if time.system_at is not None and held is None:
            if row["created_later"]:
                continue
            raise GraphReadError("registry_history_unavailable")
        source = _check_source((held or {}).get("table_name") or row["table_name"], row["kind"])
        if row["id"] in routes:
            raise GraphReadError("registry_history_ambiguous")
        routes[row["id"]] = RowRoute(
            row["id"],
            source,
            row["kind"],
            row["state"] == "tombstoned" or (held or {}).get("state") == "tombstoned",
            bool(row["revoked"]),
            row["occurred_at"],
            row["content_hash"] or (held or {}).get("content_hash"),
        )
    return routes


#: Touches of a message. At a replay clock a touch stands on its own: its
#: parent's hide never revokes it, and the parent's content stays hidden.
_TOUCHES = frozenset({"message_edit", "message_reaction", "message_delete"})


def _row_revoked(
    unit: str | sa.BindParameter[str], source: str, key: Any, native: Any,
    claim: Any, message_id: Any, digest: Any = None, *, replay: Any = False,
) -> Any:
    revoked: sa.ColumnElement[bool] = sa.func.nora_graph_revoked(unit, key, source, native)
    if source in {"claim_support", "lesson_tally"}:
        revoked |= sa.func.nora_graph_revoked(unit, claim)
    if source == "media_item":
        revoked |= sa.func.nora_media_revoked(unit, digest)
    if source == "media_item" or (source in _TOUCHES and replay is not True):
        message = MESSAGES.c
        hidden = ~sa.exists(
            sa.select(1).where(
                message.id == message_id,
                message.unit == unit,
                visible_message_parent(),
            )
        )
        revoked |= hidden if source == "media_item" or replay is False else sa.and_(
            ~replay, hidden,
        )
    return revoked


def _stay_label(c: Any, unit: Any) -> sa.ScalarSelect[str]:
    place = PRESENCE_DERIVED_PLACES.c
    return sa.select(place.label).where(
        place.id == c.place_id, place.unit == unit,
        ~sa.func.nora_graph_revoked(unit, place.graph_id),
        place.excluded_identities.contained_by(c.excluded_identities),
        place.lineage == c.lineage,
    ).scalar_subquery()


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


def media_reading(sha256: Any, at: datetime | None) -> sa.ColumnElement[Any]:
    """A media item's reading through the database's one definition (`nora_media_reading`).

    The current head with no `at`; at a past `at`, the version `held_at` it, else empty."""
    if at is None:
        return sa.func.nora_media_reading(sha256, type_=JSONB)
    return sa.func.nora_media_reading_of(_held_media(sha256, at).scalar_subquery(), type_=JSONB)


def _held_media(sha256: Any, at: datetime) -> sa.Select[Any]:
    history = ROW_HISTORY.c
    return sa.select(sa.case((history.op != "delete", history.image)).label("image")).where(
        held_at("media_objects", at),
        history.row_key == sa.func.jsonb_build_object("sha256", sha256, type_=JSONB),
    ).order_by(history.recorded_at.desc(), history.id.desc()).limit(1)


#: What an episode's end determines: gone while the episode is still open at the clock.
_END_FIELDS = {
    "presence_stays": ("valid_to", "ended_ts", "fix_count"),
    # A trip's road sequence accrues to its end: no faithful prefix at the clock is kept.
    "presence_trips": (
        "valid_to", "ended_ts", "fix_count", "distance_m", "avg_speed_kmh", "sequence",
        "corridor_id", "to_place",
    ),
    "rollup_colocation": ("valid_to", "valid_to_ms", "as_of_ms", "stay_count"),
    "rollup_outing": ("valid_to", "valid_to_ms", "as_of_ms"),
}
#: What a writer revises in place after an episode opens (a place's label, a relink): at a
#: clock it shows only as the version held then. A stay's label is its place's.
_REVISED = {
    "presence_stays": ("address",),
    "rollup_colocation": ("place_label",),
    "rollup_outing": ("place_label", "district", "city"),
}
#: Rollups whose value accrues inputs until their span ends: unavailable while it is open.
SPAN_ROLLUPS = frozenset({
    "presence_derived_places", "presence_corridors", "rollup_response", "rollup_tie",
    "rollup_daybook",
})


@dataclass(frozen=True, slots=True)
class Held:
    """Versions held at a clock, given as joined columns; one not given is read per row.

    `row` is the row's own version, `place` a stay's place, `reading` a media item's
    `media_objects` version (a delete as NULL). A given column NULL means none held."""

    row: Any = None
    place: Any = None
    reading: Any = None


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


def _stay_label_at(c: Any, unit: Any, at: datetime, held: Held) -> sa.ColumnElement[Any]:
    """The stay's label at `at`: its place as held then, through the stay's link held then."""
    place = held.place
    if place is None:
        row = _held_version("presence_stays", _id_key(c.id), at) if held.row is None else held.row
        place = _held_version("presence_derived_places", _id_key(row["place_id"]), at)
    return sa.case((place.is_(None), sa.null()), (sa.and_(
        ~sa.func.nora_graph_revoked(unit, place.op("->>")("graph_id")),
        place["excluded_identities"].op("<@")(sa.func.to_jsonb(c.excluded_identities)),
        place["lineage"] == c.lineage,
    ), sa.func.coalesce(place.op("->>")("label"), "unlabelled place")),
        else_="unlabelled place")


def _trip_place(
    trip: Any, unit: Any, at: datetime | None, *, arrival: bool,
) -> sa.ScalarSelect[Any]:
    bounds = PRESENCE_STAYS.c
    boundary = bounds.started_ts if arrival else bounds.ended_ts
    gap = boundary - trip.ended_ts if arrival else trip.started_ts - boundary
    row = None if at is None else _held_version("presence_stays", _id_key(bounds.id), at)
    label = (_stay_label(bounds, unit) if at is None
             else _stay_label_at(bounds, unit, at, Held(row=row)))
    address = bounds.address if row is None else row.op("->>")("address")
    return sa.select(sa.func.coalesce(sa.func.nullif(label, "unlabelled place"), address)).where(
        bounds.unit == unit, bounds.build_id == trip.build_id,
        bounds.subject_id == trip.subject_id, bounds.circle_id == trip.circle_id,
        bounds.state == "live", gap.between(0, DWELL_CAP_MS), visible_to_reads(PRESENCE_STAYS),
        ~aggregate_unavailable(PRESENCE_STAYS),
        bounds.excluded_identities.contained_by(trip.excluded_identities),
        bounds.lineage == trip.lineage, bounds.exposure == trip.exposure,
        bounds.origin_room.is_not_distinct_from(trip.origin_room),
        *(() if row is None else (row.is_not(None), bounds.valid_from <= at)),
    ).order_by(gap, bounds.id).limit(1).scalar_subquery()


def _without(image: Any, fields: Iterable[str]) -> Any:
    for field in fields:
        image = image.op("-")(sa.literal(field, sa.Text))
    return image


_SOCIAL_CONTENT = ("network", "item_id", "unit", "location", "media_ref")


def _social_content(c: Any, at: datetime | None) -> sa.ColumnElement[Any]:
    kept = sa.func.unnest(sa.func.string_to_array(c["media_ref"], ",")).table_valued(
        sa.column("sha256", sa.Text), with_ordinality="position",
    ).render_derived()
    digest = kept.c.sha256
    image: sa.ColumnElement[Any]
    # A kept key can lack index metadata. Preserve its slot without inferring its type.
    if at is None:
        source = kept.outerjoin(MEDIA_OBJECTS, MEDIA_OBJECTS.c.sha256 == digest)
        image = sa.func.to_jsonb(MEDIA_OBJECTS.table_valued(), type_=JSONB)
    else:
        version = _held_media(digest, at).lateral()
        source = kept.outerjoin(version, sa.true())
        image = version.c.image
    reading = sa.func.nora_media_reading_of(image, type_=JSONB).op("||")(
        sa.func.jsonb_build_object("media_type", image.op("->>")("media_type")),
    )
    media = (
        sa.select(sa.func.jsonb_agg(aggregate_order_by(reading, kept.c.position)))
        .select_from(source).where(digest != "", visible_media(digest, unit=c["unit"]))
        .correlate_except(source).scalar_subquery()
    )
    p = SOCIAL_PERCEPTION.c
    attempts = sa.select(p.outcome).where(p.network == c["network"], p.item_id == c["item_id"])
    if at is not None:
        attempts = attempts.where(p.recorded_at <= at)
    outcome = (
        attempts.order_by(p.recorded_at.desc(), p.id.desc()).limit(1)
        .correlate_except(SOCIAL_PERCEPTION).scalar_subquery()
    )
    details = sa.func.jsonb_build_object(
        "location", current_place(c, at=at), "media", media, "media_outcome", outcome, type_=JSONB,
    )
    return sa.case(
        (social_item_hidden(c["network"], c["item_id"]),
         sa.cast({"media_withheld": True, "location": None}, JSONB)),
        else_=details,
    )


def content_image(
    source: str, table: Any, unit: Any, at: datetime | None, held: Held | None = None,
) -> Any:
    """Project live or clock-held content for rendering and search."""
    c = table.c
    held = held or Held()
    image: Any = sa.func.to_jsonb(table.table_valued(), type_=JSONB)
    if source == "media_item":
        reading = (
            media_reading(c.sha256, at) if at is None or held.reading is None
            else sa.func.nora_media_reading_of(held.reading, type_=JSONB)
        )
        image = image.op("||")(reading)
    if source == "social_item":
        image = image.op("||")(_social_content(c, at))
    if source == "presence_stays":
        label = (
            sa.func.coalesce(_stay_label(c, unit), "unlabelled place") if at is None
            else _stay_label_at(c, unit, at, held)
        )
        image = image.op("||")(sa.func.jsonb_strip_nulls(
            sa.func.jsonb_build_object("place_label", label, type_=JSONB),
        ))
    if source == "presence_trips":
        image = image.op("||")(sa.func.jsonb_strip_nulls(sa.func.jsonb_build_object(
            "from_place", _trip_place(c, unit, at, arrival=False),
            "to_place", _trip_place(c, unit, at, arrival=True),
            type_=JSONB,
        )))
    if at is None or source not in EPISODE_SOURCES:
        return image
    row = _held_version(source, _id_key(c.id), at) if held.row is None else held.row
    if fields := _REVISED.get(source):
        kept = sa.func.jsonb_build_object(
            *(part for field in fields for part in (field, row[field])), type_=JSONB,
        )
        image = _without(image, fields).op("||")(sa.func.jsonb_strip_nulls(kept))
    still_open = _without(image, _END_FIELDS[source]).op("||")(
        sa.func.jsonb_build_object("open", sa.true(), type_=JSONB),
    )
    closed = _closed_by(row, at)
    return sa.case(
        (_open_now(c, at), still_open), (closed.is_(True), image), (closed.is_(False), still_open),
        # No version held then says how it stood: shown open, and the read counts it.
        else_=still_open.op("||")(sa.func.jsonb_build_object("open_unproven", sa.true(),
                                                             type_=JSONB)),
    )


def _open_now(c: Any, at: datetime) -> sa.ColumnElement[bool]:
    """Open at `at` on the row itself: no end yet, an end after `at`, or still in progress."""
    ongoing = sa.cast(c.open, sa.Boolean).is_(True) if "open" in c else sa.false()
    return sa.or_(c.valid_to.is_(None), c.valid_to > at, ongoing)


def _closed_by(row: Any, at: datetime) -> sa.ColumnElement[Any]:
    """Whether the version `row` held at `at` records the end by then; NULL with none held."""
    ended = sa.func.coalesce(
        sa.cast(row.op("->>")("valid_to"), sa.DateTime(timezone=True)) <= at, sa.false(),
    )
    still = sa.func.coalesce(sa.cast(row.op("->>")("open"), sa.Boolean), sa.false())
    return sa.case((row.is_(None), sa.null()), else_=sa.and_(ended, ~still))


def episode_open(source: str, c: Any, at: datetime, held: Held | None = None) -> Any:
    """An episode is open at `at` unless the version held then records its end: what a live
    read at `at` showed. Without a held version it is open, failing closed."""
    given = None if held is None else held.row
    row = _held_version(source, _id_key(c.id), at) if given is None else given
    return sa.or_(_open_now(c, at), ~sa.func.coalesce(_closed_by(row, at), sa.false()))


def _changed_after(table: Any, at: Any) -> sa.ColumnElement[bool]:
    """An exchange one of whose cited messages was edited or deleted after `at`."""
    e, m = EDGE.alias("clock_cites"), MESSAGES.alias("clock_cited")
    at_ms = sa.cast(sa.func.extract("epoch", at) * 1000, sa.BigInteger)
    touched = sa.or_(*(
        sa.exists(sa.select(1).where(t.c.message_id == m.c.id, t.c.ts > at_ms))
        for t in (MESSAGE_DELETE.alias("clock_delete"), MESSAGE_EDIT.alias("clock_edit"))
    ))
    changed = sa.exists(sa.select(1).select_from(
        e.join(m, sa.and_(m.c.unit == e.c.unit, m.c.graph_id == e.c.dst_id)),
    ).where(
        e.c.unit == table.c.unit, e.c.src_id == table.c.graph_id, e.c.type == "cites", touched,
    ))
    # A CASE, so a live read (no clock) never runs the scan.
    return sa.case((sa.cast(at, sa.DateTime(timezone=True)).is_not(None), changed))


def _live_rows(
    source: str,
    unit: str,
    ids: tuple[str, ...] | sa.Select[Any] | sa.CompoundSelect[Any],
    *,
    content: bool,
    event_ceiling: datetime | None = None,
) -> sa.Select[Any]:
    table = METADATA.tables[source]
    c = table.c
    key = c["graph_id"] if "graph_id" in c else c["id"]
    image = (
        content_image(source, table, unit, event_ceiling) if content
        else _live_image(source, table, content=False, clock=event_ceiling)
    )
    native = sa.cast(c.id, sa.Text) if "id" in c else sa.null()
    revoked = _row_revoked(
        unit, source, key, native, c.get("claim_id"), c.get("message_id"), c.get("sha256"),
        replay=event_ceiling is not None,
    )
    source_table = table
    if source == "messages" and content:
        from nora.infra.sql.audit import _latest_edit

        before = int(event_ceiling.timestamp() * 1000) if event_ceiling else None
        latest = _latest_edit(edits_before=before)
        source_table = table.outerjoin(latest, sa.true())
        updated = sa.func.jsonb_build_object("current_body", latest.c.body, type_=JSONB)
        safe = sa.and_(
            latest.c.ts.is_not(None),
            latest.c.exposure == c.exposure,
            latest.c.excluded_identities.contained_by(c.excluded_identities),
            latest.c.lineage == c.lineage,
        )
        image = sa.case((safe, image.op("||")(updated)), else_=image)
    return sa.select(
        key.label("graph_id"), image.label("image"), revoked.label("revoked"),
    ).select_from(source_table).where(
        c.unit == unit,
        key.in_(ids),
        *((c.build_id == current_build_id(),) if "build_id" in c else ()),
    )


def _live_image(source: str, table: sa.Table, *, content: bool, clock: Any = None) -> Any:
    """`clock` (or NULL live) marks a touched exchange and a span still accruing then."""
    if content:
        return sa.func.to_jsonb(table.table_valued(), type_=JSONB)
    fields = (*_PLANES, *_EXTRA_SCOPE.get(source, ()))
    pairs: list[Any] = [
        value for name in fields if name in table.c for value in (name, table.c[name])
    ]
    if source == "entity":
        pairs.extend(("possible_successor", _entity_has_successor(table)))
    if source == "graph_exchange":
        pairs.extend(("aggregate_unavailable", sa.func.nora_exchange_revoked(
            table.c.unit, sa.func.to_jsonb(table.c.members),
        )))
        if clock is not None:
            pairs.extend(("changed_after_clock", _changed_after(table, clock)))
    if source in SPAN_ROLLUPS and clock is not None:
        pairs.extend(("open_at_clock", table.c.valid_to > clock))
    if source in AGGREGATE_FAMILIES and "build_id" in table.c:
        pairs.extend((
            "aggregate_unavailable", aggregate_unavailable(table),
            "lineage", sa.case(
                (table.c.lineage == sa.cast(sa.literal("{}"), JSONB), table.c.build_lineage),
                else_=table.c.lineage,
            ),
        ))
    return sa.func.jsonb_build_object(*pairs, type_=JSONB)


def _entity_has_successor(table: sa.Table) -> sa.ColumnElement[bool]:
    newer = table.alias("entity_successor").c
    edge = EDGE.c
    return sa.or_(
        sa.exists(sa.select(1).where(
            newer.unit == table.c.unit, newer.replaces == table.c.id,
        ).correlate(table)),
        sa.exists(sa.select(1).where(
            edge.unit == table.c.unit, edge.src_id == table.c.id,
            edge.type == "merged_into", edge.state == "live",
        ).correlate(table)),
    )


def _structure_at_route(source: str) -> sa.ScalarSelect[Any]:
    table = METADATA.tables[source]
    c = table.c
    key = c["graph_id"] if "graph_id" in c else c["id"]
    image = _live_image(source, table, content=False, clock=ROUTE_CLOCK)
    native = sa.cast(c.id, sa.Text) if "id" in c else sa.null()
    revoked = _row_revoked(
        ROUTE_UNIT, source, key, native, c.get("claim_id"), c.get("message_id"), c.get("sha256"),
        replay=ROUTE_REPLAY,
    )
    return sa.select(sa.func.jsonb_build_array(image, revoked, type_=JSONB)).where(
        c.unit == ROUTE_UNIT, key == REGISTRY.c.id,
        *((c.build_id == current_build_id(),) if "build_id" in c else ()),
    ).correlate(REGISTRY).scalar_subquery()


def route_params(unit: str, time: GraphReadTime | None) -> dict[str, object]:
    """The values `live_route_statement` binds for one read: its unit and replay clock."""
    ceiling = None if time is None else time.event_ceiling
    return {ROUTE_UNIT.key: unit, ROUTE_REPLAY.key: ceiling is not None,
            ROUTE_CLOCK.key: ceiling}


async def read_live_structure(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...], time: GraphReadTime | None = None,
) -> tuple[dict[str, RowRoute], dict[str, tuple[Mapping[str, Any], bool]]]:
    if not ids:
        return {}, {}
    selected = live_route_statement().where(REGISTRY.c.id.in_(ids))
    return live_route_values(await conn.execute(selected, route_params(unit, time)))


@lru_cache(maxsize=1)
def live_route_statement() -> sa.Select[Any]:
    """One immutable SQL template for all live routes, bound on execution."""
    r = REGISTRY.c
    paths = {source: _structure_at_route(source)
             for source in (*_KIND_TABLES, *ITEM_SOURCES, *AGGREGATE_FAMILIES)}
    image_at_route = sa.case(paths, value=r.table_name)
    # A native version already checks revocation of both keys. Only a route
    # without a version needs a separate check of its registry key.
    route_only = sa.func.jsonb_build_array(
        sa.null(), sa.func.nora_graph_revoked(r.unit, r.id), type_=JSONB,
    )
    return sa.select(
        r.id, r.table_name, r.kind, r.state, r.occurred_at, r.content_hash,
        sa.func.coalesce(sa.case((r.state != "tombstoned", image_at_route)), route_only),
    ).where(r.unit == ROUTE_UNIT)


def live_route_values(rows) -> tuple[
    dict[str, RowRoute], dict[str, tuple[Mapping[str, Any], bool]],
]:
    routes = {}
    versions = {}
    for key, table_name, kind, state, occurred, digest, version, *_ in rows:
        source = _check_source(table_name, kind)
        image, revoked = version
        routes[key] = RowRoute(
            key, source, kind, state == "tombstoned", bool(revoked), occurred, digest,
        )
        if image is not None:
            versions[key] = (image, bool(revoked))
    return routes, versions


async def read_known_live_rows(
    conn: AsyncConnection,
    unit: str,
    source: str,
    keys: sa.Select[Any] | sa.CompoundSelect[Any],
) -> tuple[tuple[str, ...], dict[str, RowRoute], dict[str, tuple[Mapping[str, Any], bool]]]:
    routed = keys.cte("known_graph_keys").prefix_with("MATERIALIZED", dialect="postgresql")
    key = next(iter(routed.c))
    rows = _live_rows(source, unit, sa.select(key), content=False).subquery()
    r = REGISTRY.c
    query = sa.select(
        key, r.table_name, r.kind, r.state, r.occurred_at, r.content_hash, rows.c.image,
        sa.func.coalesce(rows.c.revoked, sa.func.nora_graph_revoked(unit, key)).label("revoked"),
    ).select_from(routed).outerjoin(
        REGISTRY, (r.unit == unit) & (r.id == key),
    ).outerjoin(rows, rows.c.graph_id == key)
    ids = []
    routes = {}
    versions = {}
    for graph_id, table_name, kind, state, occurred_at, digest, image, revoked in (
        await conn.execute(query)
    ):
        if _check_source(table_name, kind) != source:
            raise GraphReadError("registry_route_unavailable")
        ids.append(graph_id)
        routes[graph_id] = RowRoute(
            graph_id, source, kind, state == "tombstoned", bool(revoked), occurred_at, digest,
        )
        if image is not None:
            versions[graph_id] = (image, bool(revoked))
    return tuple(sorted(ids)), routes, versions


async def read_media_inputs(
    conn: AsyncConnection, unit: str, ids: Iterable[str],
) -> dict[str, tuple[str, str]]:
    """Each live, visible media item's held-bytes key and media type."""
    keys = tuple(sorted(set(ids)))
    if not keys:
        return {}
    rows = _live_rows("media_item", unit, keys, content=False).subquery()
    found = await conn.execute(sa.select(rows.c.graph_id, rows.c.image).where(~rows.c.revoked))
    return {
        graph_id: (image["sha256"], image["media_type"])
        for graph_id, image in found if image["state"] == "live"
    }


def _history_rows(
    source: str,
    unit: str,
    ids: tuple[str, ...],
    at: datetime,
    *,
    content: bool,
) -> sa.Select[Any]:
    versions = _as_of(at, source, unit, ids).subquery()
    image: sa.ColumnElement[Any] = versions.c.image
    id_key = image.op("->>")(sa.literal_column("'id'"))
    claim_key = image.op("->>")(sa.literal_column("'claim_id'"))
    message_id = image.op("->>")(sa.literal_column("'message_id'")).cast(sa.BigInteger)
    digest = image.op("->>")(sa.literal_column("'sha256'"))
    revoked = _row_revoked(
        unit, source, versions.c.graph_id, id_key, claim_key, message_id, digest,
    )
    if source == "graph_exchange":
        revoked = sa.or_(revoked, sa.func.nora_exchange_revoked(unit, image["members"]))
    if content and source == "media_item":
        image = image.op("||")(media_reading(digest, at))
    if content and source == "social_item":
        social_fields = {field: image.op("->>")(field) for field in _SOCIAL_CONTENT}
        image = image.op("||")(_social_content(social_fields, at))
    if not content:
        fields = (*_PLANES, *_EXTRA_SCOPE.get(source, ()))
        pairs: list[Any] = [value for name in fields for value in (name, image[name])]
        if source in AGGREGATE_FAMILIES and "build_id" in METADATA.tables[source].c:
            native = id_key if source != "presence_place_rhythm" else sa.cast(
                sa.func.jsonb_build_array(image["subject_id"], image["place_id"]), sa.Text,
            )
            pairs.extend(("aggregate_unavailable", sa.func.nora_aggregate_unavailable(
                unit, source, native,
            )))
        image = sa.func.jsonb_build_object(*pairs, type_=JSONB)
    return sa.select(versions.c.graph_id, image.label("image"), revoked.label("revoked")).where(
        versions.c.op != "delete",
    )


async def read_versions(
    conn: AsyncConnection,
    unit: str,
    routes: Iterable[RowRoute],
    time: GraphReadTime,
    *,
    content: bool,
) -> dict[str, tuple[Mapping[str, Any], bool]]:
    by_source: dict[str, list[str]] = defaultdict(list)
    for route in routes:
        by_source[route.source].append(route.graph_id)
    queries = []
    for source, ids in by_source.items():
        if time.system_at is not None and source in HISTORY_TABLES:
            queries.append(_history_rows(source, unit, tuple(ids), time.system_at, content=content))
        else:
            live = _live_rows(
                source, unit, tuple(ids), content=content, event_ceiling=time.event_ceiling,
            )
            if time.system_at is not None:
                recorded = APPEND_ONLY.get(source)
                if recorded is None:
                    raise GraphReadError("row_history_unavailable")
                live = live.where(METADATA.tables[source].c[recorded] <= time.system_at)
            queries.append(live)
    if not queries:
        return {}
    query = queries[0] if len(queries) == 1 else sa.union_all(*queries)
    rows = {}
    for row in await conn.execute(query):
        if row.graph_id in rows:
            raise GraphReadError("row_version_ambiguous")
        rows[row.graph_id] = (cast(Mapping[str, Any], row.image), bool(row.revoked))
    return rows
