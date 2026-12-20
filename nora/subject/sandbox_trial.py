"""Rewind a disposable registered eval clone before any subject reads it."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_registration import identities_column
from nora.infra.sql.cognitive_graph_schema import _observed_tables, _registration_planes
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.history import CAPTURE_SETTING, HISTORY_TABLES, _history_as_of
from nora.infra.sql.schema import EVENTS, METADATA, ROW_HISTORY
from nora.infra.sql.snapshot_at import (
    _insert_sql,
    _rebuild_derived,
    _reset_sequences,
    _target_columns,
    copied_tables,
)
from nora.memory import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.sandbox_restore import harness_engine
from nora.subject.trial_foreign_keys import (
    apply_delete_actions,
    foreign_key_orphans,
    require_no_orphans,
)
from nora.subject.trial_time_gate import (
    ClockChecks,
    cut_parameters,
    end_parameters,
    future_predicates,
    future_rows,
)

#: The database names a run creates for itself: a trial or template clone, or `<source>_sb_<hex>`.
_DISPOSABLE_CLONE = re.compile(
    r"(?:nora_e6_(?:trial|template)_(?:[0-9a-f]{12}_){2}|.+_sb_)[0-9a-f]{12}")
_GRAPH_TYPES = frozenset({"entity", "claim", "intention", "edge"})
_STORED_GRAPH_SOURCES = ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()
_GRAPH_SOURCES = _STORED_GRAPH_SOURCES | _GRAPH_TYPES
# These rolling outputs have no reliable history image. Stays, trips, fixes
# and named places remain rewindable inputs to the historical tool reads.
_MOBILITY_SPANS = {"presence_derived_places": ("presence_stays", "place_id"),
                   "presence_corridors": ("presence_trips", "corridor_id")}
_MOBILITY_BUCKETS = ("presence_occupancy", "presence_place_rhythm")
_RETIRED_MOBILITY = "presence_corridor_speed"
DERIVED_MOBILITY = _MOBILITY_SPANS.keys() | {*_MOBILITY_BUCKETS, _RETIRED_MOBILITY}
_DELTA = sa.table("trial_delta", sa.column("table_name"), sa.column("row_key"), sa.column("image"))


async def _stage(
    conn: AsyncConnection, at: datetime, template_cut: datetime, *,
    only: frozenset[str] | None = None,
) -> None:
    """Stage prior images and known births for keys written in the rewind interval."""
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_delta (
            table_name text, row_key jsonb, image jsonb, PRIMARY KEY (table_name, row_key)
        ) ON COMMIT DROP
    """))
    history = ROW_HISTORY.c
    changed = sa.select(
        history.table_name, history.row_key,
        sa.func.bool_or(history.op.in_(("insert", "backfill"))).label("born_in_gap"),
    ).where(
        history.table_name == sa.bindparam("family"),
        history.recorded_at > at, history.recorded_at <= template_cut,
    ).group_by(history.table_name, history.row_key).subquery()
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_graph_delta (
            unit text, id text, source text, PRIMARY KEY (unit, id, source)
        ) ON COMMIT DROP
    """))
    families = await conn.scalars(sa.select(history.table_name).where(
        history.recorded_at > at, history.recorded_at <= template_cut,
    ).distinct())
    for family in families:
        if only is not None and family not in only:
            continue
        if family not in HISTORY_TABLES or family in DERIVED_MOBILITY:
            continue
        prior = (
            _history_as_of(family, at)
            .with_only_columns(history.image)
            .where(history.row_key == changed.c.row_key)
            .correlate(changed)
            .order_by(None)
            .order_by(history.recorded_at.desc(), history.id.desc())
            .limit(1)
            .lateral()
        )
        insert = sa.insert(_DELTA).from_select(
            ("table_name", "row_key", "image"),
            sa.select(changed.c.table_name, changed.c.row_key, prior.c.image).select_from(
                changed.outerjoin(prior, sa.true()),
            ).where(sa.or_(prior.c.image.is_not(None), changed.c.born_in_gap, only is not None)),
        )
        await conn.execute(insert, {"family": family})


async def _stage_clock_updates(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks],
    at: datetime, params: dict[str, object], *, indexed: bool,
) -> None:
    """Find earlier images for retained rows with future clocks outside the history interval."""
    history = ROW_HISTORY.c
    for family, keys in HISTORY_TABLES.items():
        if family in DERIVED_MOBILITY:
            continue
        checks = clocks.get(("public", family))
        if checks is None or not checks.updates:
            continue
        table = sa.table(family, *(sa.column(key) for key in keys))
        fields = [field for key in keys for field in (sa.literal_column(f"'{key}'"), table.c[key])]
        row_key = sa.func.jsonb_build_object(*fields)
        staged = sa.select(_DELTA.c.row_key).where(
            _DELTA.c.table_name == family, _DELTA.c.row_key == row_key,
        ).exists()
        candidates = sa.select(row_key.label("row_key")).where(
            sa.text(checks.update_only(indexed=indexed, bounded="through_at" in params)), ~staged,
        ).subquery()
        prior = (
            _history_as_of(family, at)
            .with_only_columns(history.image)
            .where(history.row_key == candidates.c.row_key)
            .correlate(candidates)
            .order_by(None)
            .order_by(history.recorded_at.desc(), history.id.desc())
            .limit(1)
            .lateral()
        )
        images = sa.select(sa.literal(family), candidates.c.row_key, prior.c.image).select_from(
            candidates.join(prior, sa.true()),
        )
        await conn.execute(pg_insert(_DELTA).from_select(
            ("table_name", "row_key", "image"), images,
        ).on_conflict_do_nothing(), params)


def _registration_columns(table: str) -> set[str]:
    """Use the deployed source planes and the columns reused by registration."""
    for name, *definition in _observed_tables():
        if name == table:
            return {
                "unit", identities_column(table),
                *(field.name for field in _registration_planes(name, *definition)
                  if isinstance(field, sa.Column)),
            }
    raise EvidenceError("trial cut: missing graph registration planes")


async def _keep_registration(
    conn: AsyncConnection, table: str, registration_cut: datetime,
) -> None:
    """Retain the template's cutover placement while rewinding source-owned data."""
    if table == "presence_fixes":
        # Raw fixes get a unit via SqlStoredRows.backfill_presence_fix_units.
        columns = {"unit"}
        placed = "t.unit IS NOT NULL AND delta.image->>'unit' IS NULL"
    elif table in _STORED_GRAPH_SOURCES:
        columns = _registration_columns(table)
        # AggregatePlanes relinks these foreign keys when it chooses a unit copy.
        if table.startswith("presence_"):
            columns.update(set(METADATA.tables[table].c.keys()) & {"place_id", "corridor_id"})
        placed = (
            "EXISTS (SELECT FROM registry r WHERE (r.id, r.unit) = (t.graph_id, t.unit) "
            "AND r.table_name = :family AND r.registered_at > :registration_cut)"
        )
    else:
        return
    overlay = ", ".join(f"""'{name}', t."{name}" """ for name in sorted(columns))
    await conn.execute(sa.text(
        "UPDATE trial_delta d SET image = d.image || placed.planes FROM ("  # noqa: S608
        f"SELECT delta.row_key, jsonb_build_object({overlay}) AS planes "
        f'FROM trial_delta delta, jsonb_populate_record(NULL::"{table}", delta.row_key) k '
        f'JOIN "{table}" t ON {_key_match(table)} '
        f"WHERE delta.table_name = :family AND delta.image IS NOT NULL AND {placed}"
        ") placed WHERE d.table_name = :family AND d.row_key = placed.row_key"
    ), {"family": table, "registration_cut": registration_cut})


#: The key column whose NULL is itself a key: an unscoped placement, or anyone at all.
_NULL_KEYS = {"presence_places": "unit", "access_statement": "subject_id",
              "managed_authority_block": "subject_id"}


def _key_match(table: str) -> str:
    return " AND ".join(
        f't."{key}" {"IS NOT DISTINCT FROM" if _NULL_KEYS.get(table) == key else "="} k."{key}"'
        for key in HISTORY_TABLES[table]
    )


async def _prune(conn: AsyncConnection, table: str, before_ms: int) -> None:
    """Delete births discovered in the history interval."""
    if table == "messages":
        # The transcript cut also bounds the platform timestamp (snapshot._transcript).
        await conn.execute(sa.text(
            "UPDATE trial_delta SET image = NULL WHERE table_name = 'messages' "
            "AND CAST(image->>'ts' AS bigint) > :before_ms"
        ), {"before_ms": before_ms})
    matches = _key_match(table)
    await conn.execute(sa.text(
        f'DELETE FROM "{table}" t USING trial_delta d, '  # noqa: S608
        f'jsonb_populate_record(NULL::"{table}", d.row_key) k '
        f'WHERE d.table_name = :family AND d.image IS NULL AND {matches}'
    ), {"family": table})


async def _prune_clock_rows(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks], params: dict[str, object],
    *, indexed: bool,
) -> set[str]:
    """Remove rows whose native creation clocks put their birth beyond the cut."""
    removed = set()
    for table in reversed(copied_tables()):
        if table in DERIVED_MOBILITY:
            continue
        checks = clocks.get(("public", table))
        if checks is None:
            continue
        predicate = checks.creation_sql(indexed=indexed, bounded="through_at" in params)
        if not predicate:
            continue
        if table in _GRAPH_SOURCES:
            key = "id" if table in _GRAPH_TYPES else "graph_id"
            result = await conn.execute(sa.text(
                f'WITH removed AS (DELETE FROM "{table}" WHERE {predicate} '  # noqa: S608
                f'RETURNING {key} AS id, unit) '
                'INSERT INTO trial_graph_delta (id, unit, source) '
                'SELECT id, unit, :family FROM removed WHERE id IS NOT NULL AND unit IS NOT NULL '
                'ON CONFLICT DO NOTHING'
            ), params | {"family": table})
        else:
            result = await conn.execute(sa.text(
                f'DELETE FROM "{table}" WHERE {predicate}'  # noqa: S608
            ), params)
        if result.rowcount:
            removed.add(table)
    return removed


async def _prune_mobility(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks],
    params: dict[str, object], *, indexed: bool,
) -> dict[str, int]:
    """Drop future mobility outputs and their native links on the rewind clone."""
    counts: dict[str, int] = {}
    for table in (*_MOBILITY_SPANS, *_MOBILITY_BUCKETS):
        # Use exactly the gate's lower bound, including when normalizing the root.
        predicate = clocks["public", table].observed_sql(indexed=indexed)
        parent = None
        if table in _MOBILITY_BUCKETS and counts["presence_derived_places"]:
            predicate += (
                " OR place_id IN (SELECT (row_key->>'id')::integer FROM trial_delta "
                "WHERE table_name = 'presence_derived_places')"
            )
        elif table in _MOBILITY_SPANS:
            child, key = _MOBILITY_SPANS[table]
            parent = f"""
                , held_keys AS (
                    INSERT INTO trial_delta (table_name, row_key)
                    SELECT :family, jsonb_build_object('id', id) FROM removed
                ), unlinked AS (
                    UPDATE "{child}" c SET "{key}" = NULL
                    WHERE c."{key}" IN (SELECT id FROM removed)
                       OR c.id IN (
                           SELECT (d.row_key->>'id')::integer FROM trial_delta d
                           WHERE d.table_name = :child AND d.image IS NOT NULL
                             AND (d.image->>'{key}') IS NOT NULL AND NOT EXISTS (
                                 SELECT FROM "{table}" p WHERE p.id = (d.image->>'{key}')::integer
                             ) AND (d.image->>'{key}')::integer = c."{key}"
                       )
                    RETURNING graph_id, unit
                ), stale_links AS (
                    INSERT INTO trial_graph_delta (id, unit, source)
                    SELECT graph_id, unit, :child FROM unlinked
                    WHERE graph_id IS NOT NULL AND unit IS NOT NULL ON CONFLICT DO NOTHING
                )
            """  # noqa: S608 -- static mobility parent/child columns
        # A later link must not restore this registration from an earlier image.
        returning = "id, graph_id, unit" if parent else "graph_id, unit"
        binds = {"family": table, "child": _MOBILITY_SPANS.get(table, ("", ""))[0]}
        count = await conn.scalar(sa.text(
            f'WITH removed AS (DELETE FROM "{table}" WHERE {predicate} '  # noqa: S608
            f'RETURNING {returning}), graph_keys AS ('
            'INSERT INTO trial_graph_delta (id, unit, source) '
            'SELECT graph_id, unit, :family FROM removed '
            'WHERE graph_id IS NOT NULL AND unit IS NOT NULL ON CONFLICT DO NOTHING), '
            "registry_history AS (DELETE FROM row_history h USING removed "
            "WHERE h.table_name = 'registry' AND h.row_key = "
            "jsonb_build_object('id', removed.graph_id, 'unit', removed.unit))"
            f'{parent or ""} SELECT count(*) FROM removed'
        ), params | binds)
        counts[table] = int(count or 0)
    # The retired speed table has no graph plane and snapshots leave it empty.
    # The catalog gate still checks its clock on existing kept templates.
    speed = clocks["public", _RETIRED_MOBILITY].observed_sql()
    result = await conn.execute(sa.text(
        f"DELETE FROM presence_corridor_speed WHERE {speed} "  # noqa: S608
        "OR corridor_id IN (SELECT (row_key->>'id')::integer FROM trial_delta "
        "WHERE table_name = 'presence_corridors')"
    ), params)
    counts[_RETIRED_MOBILITY] = result.rowcount
    return counts


async def _restore(conn: AsyncConnection, table: str) -> None:
    """Reinstate prior images using the snapshot's defaults and parent guards."""
    columns = await _target_columns(conn, table)
    keys = HISTORY_TABLES[table]
    conflict = ", ".join(f'"{key}"' for key in keys)
    values = ", ".join(f'"{name}" = excluded."{name}"' for name, _, _ in columns
                       if name not in keys)
    images = "(SELECT image FROM trial_delta WHERE table_name = :family AND image IS NOT NULL) j"
    sql = _insert_sql(table, columns, images=images)
    await conn.execute(sa.text(
        f"{sql} ON CONFLICT ({conflict}) DO UPDATE SET {values}"
    ), {"family": table})


async def _remember_graph_keys(conn: AsyncConnection, table: str) -> None:
    """Capture changed graph keys from both sides so stale projections can be refreshed."""
    identity = "id" if table in _GRAPH_TYPES else "graph_id"
    matches = _key_match(table)
    await conn.execute(sa.text(
        "INSERT INTO trial_graph_delta (unit, id, source) "  # noqa: S608
        "SELECT unit, id, :family FROM ("
        f'SELECT t.unit, t."{identity}" AS id FROM trial_delta d, '
        f'jsonb_populate_record(NULL::"{table}", d.row_key) k JOIN "{table}" t ON {matches} '
        "WHERE d.table_name = :family "
        f'UNION SELECT d.image->>\'unit\', d.image->>\'{identity}\' FROM trial_delta d '
        "WHERE d.table_name = :family"
        ") keys WHERE unit IS NOT NULL AND id IS NOT NULL ON CONFLICT DO NOTHING"
    ), {"family": table})


async def _drop_registry_dependents(conn: AsyncConnection) -> None:
    # Search has a non-cascading FK. The ready projection has no FK.
    for table in ("graph_search", "graph_replay_ready_input"):
        await conn.execute(sa.text(
            f'DELETE FROM "{table}" p USING trial_delta d '  # noqa: S608
            "WHERE d.table_name = 'registry' AND d.image IS NULL "
            "AND (p.unit, p.graph_id) = (d.row_key->>'unit', d.row_key->>'id')"
        ))


async def _prune_graph(conn: AsyncConnection) -> None:
    """Evict registry and projection entries for removed source rows."""
    for table in sorted(_STORED_GRAPH_SOURCES):
        # Backfill registry rows were written during template build. An orphan of
        # a trimmed source has no independent historical fact to preserve.
        await conn.execute(sa.text(
            "INSERT INTO trial_delta (table_name, row_key) "  # noqa: S608
            "SELECT 'registry', jsonb_build_object('id', d.id, 'unit', d.unit) "
            "FROM trial_graph_delta d WHERE d.source = :family AND EXISTS ("
            "SELECT FROM registry r WHERE (r.id, r.unit) = (d.id, d.unit) "
            "AND (r.state = 'live' OR :derived_mobility) AND r.table_name = d.source) "
            "AND NOT EXISTS ("
            f'SELECT FROM "{table}" t WHERE (t.graph_id, t.unit) = (d.id, d.unit)) '
            "ON CONFLICT (table_name, row_key) DO UPDATE SET image = NULL WHERE :derived_mobility"
        ), {"family": table, "derived_mobility": table in DERIVED_MOBILITY})
    # Clock pruning can remove an index edge before its registry row is due.
    await conn.execute(sa.text("""
        INSERT INTO trial_delta (table_name, row_key)
        SELECT 'registry', jsonb_build_object('id', d.id, 'unit', d.unit)
        FROM trial_graph_delta d
        WHERE d.source = 'edge' AND d.id LIKE 'item-about:%'
          AND NOT EXISTS (SELECT FROM edge e WHERE (e.id, e.unit) = (d.id, d.unit))
        ON CONFLICT (table_name, row_key) DO UPDATE SET image = NULL
    """))
    # The computed item links have no independent lifetime. Authored pointer
    # entities remain available even when every item about them is trimmed.
    await conn.execute(sa.text("""
        WITH removed AS (
            DELETE FROM edge e USING trial_delta d
            WHERE d.table_name = 'registry' AND d.image IS NULL
              AND (e.src_id, e.unit) = (d.row_key->>'id', d.row_key->>'unit')
              AND e.type = 'about' AND e.basis = 'computed' AND e.writer = 'SqlCognitiveGraph'
            RETURNING e.id, e.unit
        )
        INSERT INTO trial_delta (table_name, row_key)
        SELECT 'registry', jsonb_build_object('id', id, 'unit', unit) FROM removed
        ON CONFLICT (table_name, row_key) DO UPDATE SET image = NULL
    """))
    await _prune_exchange_edges(conn)
    await _drop_registry_dependents(conn)
    await conn.execute(sa.text("""
        DELETE FROM registry r USING trial_delta d
        WHERE d.table_name = 'registry' AND d.image IS NULL
          AND (r.id, r.unit) = (d.row_key->>'id', d.row_key->>'unit')
    """))


async def _prune_exchange_edges(conn: AsyncConnection) -> None:
    """Retire computed links when the trial drops their keys or endpoints."""
    await conn.execute(sa.text("""
        WITH removed AS (
            DELETE FROM edge e
            WHERE e.basis = 'computed' AND e.writer = 'SqlExchanges' AND EXISTS (
                SELECT FROM unnest(ARRAY[e.id, e.src_id, e.dst_id]) key
                JOIN trial_delta d ON d.table_name = 'registry' AND d.image IS NULL
                 AND d.row_key = jsonb_build_object('id', key, 'unit', e.unit))
            RETURNING e.id, e.unit
        )
        INSERT INTO trial_delta (table_name, row_key)
        SELECT 'registry', jsonb_build_object('id', id, 'unit', unit) FROM removed
        ON CONFLICT (table_name, row_key) DO UPDATE SET image = NULL
    """))


async def _refresh_graph(conn: AsyncConnection) -> None:
    # The search writer uses an origin trigger to fill denormalized lineage.
    await conn.execute(sa.text("SELECT nora_graph_visibility_hold()"))
    await conn.execute(sa.text("""
        SELECT nora_graph_search_refresh(d.unit, d.id, d.source)
          FROM trial_graph_delta d JOIN registry r ON (r.unit, r.id) = (d.unit, d.id)
    """))


async def _remember_search_updates(
    conn: AsyncConnection, checks: ClockChecks, params: dict[str, object], *, indexed: bool,
) -> None:
    """Refresh future search observations from their surviving source rows."""
    observed = checks.observed_sql(indexed=indexed, bounded="through_at" in params)
    await conn.execute(sa.text(
        "INSERT INTO trial_graph_delta (unit, id, source) "  # noqa: S608
        "SELECT unit, graph_id, table_name FROM graph_search "
        f"WHERE table_name IS NOT NULL AND ({observed}) ON CONFLICT DO NOTHING"
    ), params)


@contextmanager
def _timed(steps: dict[str, float], name: str) -> Iterator[None]:
    started = time.monotonic()
    try:
        yield
    finally:
        steps[name] = time.monotonic() - started


async def _trim_history(
    conn: AsyncConnection, at: datetime, before_ms: int, through: datetime | None,
) -> None:
    history = ROW_HISTORY.c
    recorded = sa.delete(ROW_HISTORY).where(history.recorded_at > at)
    superseded = sa.update(ROW_HISTORY).where(history.superseded_at > at)
    message_ts = sa.cast(history.image.op("->>")(sa.literal_column("'ts'")), sa.BigInteger)
    messages = sa.delete(ROW_HISTORY).where(
        history.table_name == sa.literal_column("'messages'"), message_ts > before_ms,
    )
    if through is not None:
        recorded = recorded.where(history.recorded_at <= through)
        superseded = superseded.where(history.superseded_at <= through)
        messages = messages.where(message_ts <= end_parameters(through)["through_before_ms"])
    await conn.execute(recorded)
    await conn.execute(messages)
    await conn.execute(superseded.values(superseded_at=None, superseded_by=None))


async def _clear_future_event_venues(conn: AsyncConnection, at: datetime) -> None:
    # The legacy GatheringService._resolve_venue wrote these cached fields
    # (removed in 501a591a2). Retain the requested venue text and schedule.
    await conn.execute(sa.update(EVENTS).where(
        EVENTS.c.venue_resolved_at > at,
    ).values(
        venue_place_id=None, venue_name=None, venue_address=None, venue_rating=None,
        venue_price_level=sa.literal_column("DEFAULT"), venue_maps_url=None,
        venue_district=None, venue_city=None, venue_resolved_at=None,
    ))


async def _trim(
    conn: AsyncConnection, at: datetime, template_cut: datetime, before_ms: int,
    *, registration_cut: datetime, indexed: bool, steps: dict[str, float],
    mobility_deleted: dict[str, int],
) -> None:
    await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
    through = template_cut if indexed and at < template_cut else None
    with _timed(steps, "stage"):
        clocks = await future_predicates(conn)
        params = cut_parameters(at, before_ms, registration_cut)
        if through is not None:
            params.update(end_parameters(through))
        await _stage(conn, at, template_cut)
        await conn.execute(sa.text("ANALYZE trial_delta"))
        await _stage_clock_updates(conn, clocks, at, params, indexed=indexed)
        await conn.execute(sa.text("ANALYZE trial_delta"))
        families: dict[str, bool] = dict((await conn.execute(sa.text(
            "SELECT table_name, bool_or(image IS NOT NULL) FROM trial_delta GROUP BY table_name"
        ))).all())
        for table in sorted(families):
            if families[table]:
                await _keep_registration(conn, table, registration_cut)
            if table in _GRAPH_SOURCES:
                await _remember_graph_keys(conn, table)
        await _remember_search_updates(conn, clocks["public", "graph_search"], params,
                                       indexed=indexed)
    with _timed(steps, "sources"):
        await _drop_registry_dependents(conn)
        tables = copied_tables()
        for table in reversed(tables):
            if table in families:
                await _prune(conn, table, before_ms)
        for table in tables:
            if families.get(table):
                await _restore(conn, table)
                await _reset_sequences(conn, table, preserve_position=True)
        removed = await _prune_clock_rows(conn, clocks, params, indexed=indexed)
        # A usable prior image was already restored. A still-future venue
        # came from a missing or contaminated resolution image.
        await _clear_future_event_venues(conn, at)
    with _timed(steps, "mobility"):
        mobility_deleted.update(await _prune_mobility(conn, clocks, params, indexed=indexed))
    with _timed(steps, "dependencies"):
        exchange_store = SqlExchanges()
        await exchange_store.rebuild_exchanges(conn, historical=True)
        await conn.execute(sa.text("""
            INSERT INTO trial_graph_delta (unit, id, source)
            SELECT unit, graph_id, 'graph_exchange' FROM graph_exchange
            ON CONFLICT DO NOTHING
        """))
        await _prune_graph(conn)
        await apply_delete_actions(conn)
    with _timed(steps, "history"):
        await _trim_history(conn, at, before_ms, through)
    with _timed(steps, "derived"):
        pending_inputs = {"stimulus", "stimulus_retraction", "stimulus_claim",
                          "cognition_wake", "cognition_wake_outcome"}
        if through is None or pending_inputs & (families.keys() | removed):
            await conn.execute(sa.text("DELETE FROM stimulus_pending"))
            await _rebuild_derived(conn)


def _moment(before_ms: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=before_ms)


async def _gate(
    conn: AsyncConnection, at: datetime, before_ms: int, registration_cut: datetime,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    unreverted: dict[str, int] = {}
    try:
        counts, unreverted = await future_rows(conn, at, before_ms, registration_cut)
        failures = [f"{table}={count}" for table, count in counts.items() if count]
        if failures:
            detail = ", ".join(f"{table}={count}" for table, count in unreverted.items())
            suffix = f"; unreverted updates ({detail})" if detail else ""
            raise EvidenceError(f"trial cut gate: future rows ({', '.join(failures)}){suffix}")
        await require_no_orphans(conn)
    except EvidenceError:
        if (evidence := current()) is not None:
            evidence.record("trial.cut", status="ERROR", phase="gate", future_rows=counts,
                            unreverted_updates=unreverted)
        raise
    return counts


@dataclass(frozen=True)
class MomentSurvey:
    cut: str
    status: str
    future_rows: dict[str, int]
    unreverted_updates: dict[str, int]
    fk_orphans: dict[str, int]
    errors: tuple[str, ...]


async def _survey_gate(
    conn: AsyncConnection, at: datetime, before_ms: int, registration_cut: datetime,
) -> MomentSurvey:
    """Measure both gates independently on a disposable, unpublished survey link."""
    future: dict[str, int] = {}
    unreverted: dict[str, int] = {}
    orphans: dict[str, int] = {}
    errors = []
    try:
        async with conn.begin_nested():
            await future_rows(conn, at, before_ms, registration_cut, columns=(future, unreverted))
    except (EvidenceError, sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        errors.append(f"time gate unavailable ({type(exc).__name__})")
    try:
        async with conn.begin_nested():
            orphans = await foreign_key_orphans(conn, columns=True)
    except (EvidenceError, sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        errors.append(f"FK gate unavailable ({type(exc).__name__})")
    status = "ERROR" if future or orphans or errors else "PASS"
    return MomentSurvey(at.isoformat(), status, future, unreverted, orphans, tuple(errors))


async def verify_trial_cut(url: str, before_ms: int, registration_cut: datetime) -> None:
    """Read-only temporal and relational checks before subject composition."""
    engine = harness_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET TRANSACTION READ ONLY"))
            counts = await _gate(conn, _moment(before_ms), before_ms, registration_cut)
    except (sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        if (evidence := current()) is not None:
            evidence.record("trial.cut", status="ERROR", phase="gate")
        raise EvidenceError(f"trial cut gate unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    if (evidence := current()) is not None:
        evidence.record("trial.cut", status="PASS", future_rows=counts, fk_orphans=0)


def _pg_identifiers(exc: BaseException) -> dict[str, str]:
    if not isinstance(exc, DBAPIError):
        return {}
    driver = getattr(exc.orig, "__cause__", None) or exc.orig
    diag = getattr(driver, "diag", driver)
    fields = {}
    for name in ("table_name", "constraint_name"):
        value = getattr(diag, name, None)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_]+", value):
            fields[name] = value
    return fields


def is_disposable_clone(name: str) -> bool:
    """Whether `name` is a database this harness created as a disposable eval clone."""
    return _DISPOSABLE_CLONE.fullmatch(name) is not None


async def trim_trial(
    url: str, before_ms: int, template_cut: datetime, *, registration_cut: datetime | None = None,
    indexed: bool = False, steps: dict[str, float] | None = None,
    mobility_deleted: dict[str, int] | None = None,
    survey: list[MomentSurvey] | None = None,
) -> float:
    """Commit a verified rewind of a disposable clone and return trim seconds."""
    name = make_url(url).database or ""
    if not is_disposable_clone(name):
        raise EvidenceError("trial cut trim requires a disposable eval clone")
    at = _moment(before_ms)
    if at > template_cut:
        raise EvidenceError("trial cut trim: case is later than its template")
    registration_cut = registration_cut or template_cut
    started = time.monotonic()
    engine = harness_engine(url)
    phase = "replication role"
    steps = {} if steps is None else steps
    mobility_deleted = {} if mobility_deleted is None else mobility_deleted
    counts: dict[str, int] = {}
    result = None
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            phase = "trim"
            await _trim(conn, at, template_cut, before_ms, registration_cut=registration_cut,
                        indexed=indexed, steps=steps, mobility_deleted=mobility_deleted)
            phase = "replication role"
            await conn.execute(sa.text("SET LOCAL session_replication_role = origin"))
            phase = "graph refresh"
            with _timed(steps, "graph_refresh"):
                await _refresh_graph(conn)
            elapsed = time.monotonic() - started
            phase = "gate"
            with _timed(steps, "gate"):
                if survey is None:
                    counts = await _gate(conn, at, before_ms, registration_cut)
                else:
                    result = await _survey_gate(conn, at, before_ms, registration_cut)
    except (sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        identifiers = _pg_identifiers(exc)
        if (evidence := current()) is not None:
            evidence.record("trial.cut", status="ERROR", phase=phase,
                            seconds=time.monotonic() - started, steps_seconds=steps, **identifiers)
        details = "".join(f" {key}={value}" for key, value in identifiers.items())
        raise EvidenceError(
            f"trial cut {phase} unavailable ({type(exc).__name__}){details}"
        ) from None
    finally:
        await engine.dispose()
    evidence = current()
    if result is not None and survey is not None:
        survey.append(result)
        if evidence is not None:
            evidence.record("moment.survey", **asdict(result))
    elif evidence is not None:
        evidence.record("trial.cut", status="PASS", seconds=elapsed,
                        future_rows=counts, fk_orphans=0)
    return elapsed
