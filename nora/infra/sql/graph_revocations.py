"""Current revocation proofs for a historical cut, without exporting content."""

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.selectable import NamedFromClause

from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_RESTORE_REVOCATION,
    GRAPH_SEARCH,
    MEDIA_ITEM,
)
from nora.infra.sql.engine import create_readonly_sql_engine
from nora.infra.sql.graph_revocation_schema import GRAPH_MEDIA_REVOCATION
from nora.infra.sql.migrations_runner import revision_is_known
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES, SOURCE_HEALTH
from nora.memory import AGGREGATE_FAMILIES, ITEM_SOURCES

_MARK = "_source_mark"
#: A reading named by what it read: converting a registered copy retires its id.
_READING = "source_reading"
_BOUND = 100_000
_HIDDEN_PRESENCE = (
    "presence_stays", "presence_trips", "presence_derived_places", "presence_places",
)


async def lock_claim_unit(conn: AsyncConnection, unit: str) -> None:
    """Take the claim revocation trigger's lock before locking any source rows."""
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended(unit, 190193),
    )))


class RevocationsUnavailableError(ValueError):
    """Current graph revocations could not be proved for this cut."""


@dataclass(frozen=True, slots=True)
class RevocationMark:
    revision: str
    count: int
    latest: datetime | None
    profile_count: int | None = None
    profile_latest: datetime | None = None

    def as_revocation_receipt(self) -> dict[str, object]:
        receipt: dict[str, object] = {
            "revision": self.revision, "count": self.count,
            "latest": self.latest.isoformat() if self.latest is not None else None,
        }
        if self.profile_count is not None:
            receipt.update(profile_count=self.profile_count, profile_latest=(
                self.profile_latest.isoformat() if self.profile_latest is not None else None
            ))
        return receipt


@dataclass(frozen=True, slots=True)
class RestoreRevocations:
    mark: RevocationMark
    keys: tuple[tuple[str, str, str], ...]
    rollup_inputs: tuple[tuple[str | None, str | None, int | None, datetime], ...] = ()
    digest: str = field(init=False)

    def __post_init__(self) -> None:
        readback: list[object] = [self.mark.as_revocation_receipt(), self.keys]
        if self.rollup_inputs:
            readback.append(tuple(
                (unit, graph_id, native, at.isoformat())
                for unit, graph_id, native, at in self.rollup_inputs
            ))
        data = json.dumps(readback, separators=(",", ":"))
        object.__setattr__(self, "digest", hashlib.sha256(data.encode()).hexdigest())

    def revokes_native(
        self, source: str, native: str | None, *, unit: str | None = None,
        graph_id: str | None = None,
    ) -> bool:
        """Apply the current overlay to a native row acquired outside the restore database."""
        return any(
            (not scope or unit is None or scope == unit)
            and ((kind == source and key == native) or (kind == "graph" and key == graph_id))
            for scope, kind, key in self.keys
        )


async def capture_restore_revocations(
    authority: str, previous: RestoreRevocations | None = None,
) -> RestoreRevocations:
    engine = create_readonly_sql_engine(authority)
    try:
        async with asyncio.timeout(15), engine.begin() as conn:
            await conn.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            return await read_revocations_in(conn, previous)
    except (SQLAlchemyError, OSError, TimeoutError):
        raise RevocationsUnavailableError("the current revocation source is unavailable") from None
    finally:
        await engine.dispose()


async def read_revocations_in(
    conn: AsyncConnection, previous: RestoreRevocations | None = None,
) -> RestoreRevocations:
    revision = (await conn.scalars(sa.text("SELECT version_num FROM alembic_version"))).one()
    modern = await conn.scalar(sa.text("SELECT to_regclass('forget_request') IS NOT NULL"))
    hidden_presence: tuple[tuple[str, str, str, str, datetime], ...] = ()
    if not modern:
        disputes = (await conn.execute(sa.text(
            "SELECT count(*), max(recorded_at) FROM profile_dispute"
        ))).one()
        if disputes[0] or (previous is not None and (
            previous.mark.revision, previous.mark.profile_count, previous.mark.profile_latest,
        ) != (revision, *disputes)):
            raise RevocationsUnavailableError(
                "the legacy profile dispute mark changed or has rows; the cut is unavailable"
            )
        hidden = (await conn.execute(sa.text("""
            SELECT count(*), max(to_timestamp(hidden_at / 1000.0))
              FROM messages WHERE hidden_at IS NOT NULL
        """))).one()
        mark = RevocationMark(revision, *hidden, *disputes)
    else:
        mark = await _graph_mark(conn, revision)
        hidden_presence = await _hidden_presence_keys(conn)
        if hidden_presence:
            latest = max(row[4] for row in hidden_presence)
            mark = RevocationMark(revision, mark.count + len(hidden_presence),
                                  max(latest, mark.latest) if mark.latest is not None else latest)
    if not modern and previous is not None and previous.mark == mark:
        return previous
    if mark.count > _BOUND:
        raise RevocationsUnavailableError("the current revocation set exceeds the restore bound")
    keys: tuple[tuple[str, str, str], ...] = ()
    if mark.count:
        if modern:
            # An unrecognized intermediate copy may have an unfilled index.
            indexed = revision_is_known(revision) and bool(await conn.scalar(sa.text(
                "SELECT to_regclass('graph_claim_revocation') IS NOT NULL",
            )))
            keys = await _graph_keys(conn, indexed=indexed)
            keys = tuple(sorted(set(keys) | {
                key for unit, graph_id, source, native, _ in hidden_presence
                for key in ((unit, "graph", graph_id), (unit, source, native)) if key[2]
            }))
        else:
            keys = await _legacy_message_keys(conn)
    if modern:
        keys = await _with_media_revocations(conn, keys)
        keys = await _with_reading_revocations(conn, keys)
    rollup_inputs = await _rollup_inputs(conn, modern=modern) if mark.count else ()
    rollup_inputs += tuple(
        (unit, graph_id, None, at) for unit, graph_id, _, _, at in hidden_presence
    )
    return RestoreRevocations(mark, keys, rollup_inputs)


async def _with_media_revocations(
    conn: AsyncConnection, keys: tuple[tuple[str, str, str], ...],
) -> tuple[tuple[str, str, str], ...]:
    if not await conn.scalar(sa.text("SELECT to_regclass('graph_media_revocation') IS NOT NULL")):
        return keys
    media = GRAPH_MEDIA_REVOCATION.c
    # An indexed hide can outlive the source row after physical pruning.
    rows = await conn.execute(sa.select(media.unit, media.sha256).distinct().limit(_BOUND + 1))
    combined = set(keys) | {(unit, "media_objects", sha) for unit, sha in rows}
    if len(combined) > _BOUND:
        raise RevocationsUnavailableError("the current revocation set exceeds the restore bound")
    return tuple(sorted(combined))


async def _with_reading_revocations(
    conn: AsyncConnection, keys: tuple[tuple[str, str, str], ...],
) -> tuple[tuple[str, str, str], ...]:
    denied = [(unit, key) for unit, kind, key in keys if kind == "graph"]
    if not denied or await _readings_hold_units(conn):
        return keys
    rows = await conn.execute(sa.text("""
        SELECT s.unit, jsonb_build_array(s.source, s.scope, s.at_ms)::text
          FROM unnest(CAST(:units AS text[]), CAST(:ids AS text[])) denied(unit, id)
          JOIN source_health s ON (s.unit, s.graph_id) = (denied.unit, denied.id)
    """), {"units": [unit for unit, _ in denied], "ids": [key for _, key in denied]})
    combined = set(keys) | {(unit, _READING, reading) for unit, reading in rows}
    if len(combined) > _BOUND:
        raise RevocationsUnavailableError("the current revocation set exceeds the restore bound")
    return tuple(sorted(combined))


async def _readings_hold_units(conn: AsyncConnection) -> bool:
    return bool(await conn.scalar(sa.text("""
        SELECT EXISTS (SELECT FROM information_schema.columns WHERE table_schema = 'public'
                          AND table_name = 'source_health' AND column_name = 'units')
    """)))


async def _hidden_presence_keys(
    conn: AsyncConnection,
) -> tuple[tuple[str, str, str, str, datetime], ...]:
    selects = [f"""
        SELECT coalesce(p.unit, ''), p.graph_id, '{name}', coalesce(to_jsonb(p)->>'id', ''),
               coalesce(h.recorded_at, p.asserted_at)
        FROM {name} p LEFT JOIN row_history h ON h.table_name = '{name}'
            AND h.superseded_at IS NULL AND h.image->>'unit' = p.unit
            AND coalesce(h.image->>'graph_id', h.image->>'id') = p.graph_id
        WHERE p.state = 'hidden'
    """ for name in _HIDDEN_PRESENCE]  # noqa: S608 — schema-owned table names.
    query = " UNION ALL ".join(selects) + " ORDER BY 1, 2, 3, 4 LIMIT :limit"
    rows = (await conn.execute(sa.text(query), {"limit": _BOUND + 1})).all()
    if len(rows) > _BOUND or any(row[1] is None for row in rows):
        raise RevocationsUnavailableError("hidden presence coverage is unavailable")
    return tuple((row[0], row[1], row[2], row[3], row[4]) for row in rows)


async def _rollup_inputs(
    conn: AsyncConnection, *, modern: bool,
) -> tuple[tuple[str | None, str | None, int | None, datetime], ...]:
    legacy = """
        SELECT NULL::text AS unit, NULL::text AS graph_id, m.id AS native_id,
               to_timestamp(m.hidden_at / 1000.0) AS revoked_at
        FROM messages m WHERE m.hidden_at IS NOT NULL
    """
    current = """
        SELECT f.unit, target.id, coalesce(m.id, (native.image->>'id')::bigint),
               coalesce(recorded.recorded_at, f.asserted_at)
        FROM forget_request f CROSS JOIN LATERAL unnest(f.targets) target(id)
        LEFT JOIN row_history recorded ON recorded.table_name = 'forget_request'
            AND recorded.superseded_at IS NULL
            AND recorded.row_key = jsonb_build_object('id', f.id)
        LEFT JOIN messages m ON m.unit = f.unit AND m.graph_id = target.id
        LEFT JOIN LATERAL (
            SELECT image FROM row_history
            WHERE table_name = 'messages' AND image->>'unit' = f.unit
              AND coalesce(image->>'graph_id', image->>'id') = target.id
            ORDER BY recorded_at DESC, id DESC LIMIT 1
        ) native ON m.id IS NULL
        WHERE f.state = 'live'
    """
    held_hides = """
        SELECT m.unit, m.graph_id, m.id, coalesce(h.recorded_at, m.asserted_at)
        FROM messages m LEFT JOIN row_history h ON h.table_name = 'messages'
            AND h.superseded_at IS NULL AND h.row_key = jsonb_build_object('id', m.id)
        WHERE m.state = 'hidden' AND m.hidden_at IS NULL
    """
    sql = " UNION ALL ".join((legacy, current, held_hides)) if modern else legacy
    rows = (await conn.execute(sa.text(sql + " ORDER BY 1, 2, 3, 4 LIMIT :limit"),
                               {"limit": _BOUND + 1})).all()
    if len(rows) > _BOUND:
        raise RevocationsUnavailableError("the current Rollup revocation set exceeds the bound")
    return tuple((row[0], row[1], row[2], row[3]) for row in rows)


async def _legacy_message_keys(conn: AsyncConnection) -> tuple[tuple[str, str, str], ...]:
    rows = (await conn.execute(sa.text("""
        WITH denied AS (SELECT id, media_json FROM messages WHERE hidden_at IS NOT NULL)
        SELECT 'messages' AS kind, id::text AS key FROM denied
        UNION
        SELECT 'media_objects', attachment->>'sha256' FROM denied
        JOIN LATERAL jsonb_array_elements(coalesce(nullif(media_json, ''), '[]')::jsonb)
            attachment ON jsonb_typeof(attachment) = 'object'
        WHERE attachment->>'sha256' IS NOT NULL
        ORDER BY 1, 2 LIMIT :limit
    """), {"limit": _BOUND + 1})).all()
    if len(rows) > _BOUND or any(not key for _, key in rows):
        raise RevocationsUnavailableError("the current revocation targets are incomplete")
    # These legacy IDs name native rows directly and carry no graph unit.
    return tuple(("", kind, key) for kind, key in rows)


async def _graph_mark(conn: AsyncConnection, revision: str) -> RevocationMark:
    row = (await conn.execute(sa.text("""
        SELECT count(*), max(revoked_at) FROM (
            SELECT coalesce(h.recorded_at, f.asserted_at) AS revoked_at FROM forget_request f
            LEFT JOIN row_history h ON h.table_name = 'forget_request' AND h.superseded_at IS NULL
                AND h.row_key = jsonb_build_object('id', f.id)
            WHERE f.state = 'live'
            UNION ALL
            SELECT coalesce(h.recorded_at, c.asserted_at) FROM claim c
            LEFT JOIN row_history h ON h.table_name = 'claim' AND h.superseded_at IS NULL
                AND h.row_key = jsonb_build_object('id', c.id, 'unit', c.unit)
            WHERE c.state = 'hidden'
            UNION ALL
            SELECT to_timestamp(hidden_at / 1000.0) FROM messages WHERE hidden_at IS NOT NULL
            UNION ALL
            SELECT coalesce(h.recorded_at, m.asserted_at) FROM messages m
            LEFT JOIN row_history h ON h.table_name = 'messages' AND h.superseded_at IS NULL
                AND h.row_key = jsonb_build_object('id', m.id)
            WHERE m.state = 'hidden' AND m.hidden_at IS NULL
        ) marks
    """))).one()
    return RevocationMark(revision, *row)


_INDEXED_KEYS = """
    revoked(unit, id) AS (
        SELECT unit, id FROM seed
        UNION SELECT unit, graph_id FROM graph_claim_revocation
    )
"""

# A source can precede the projection. The upgrade parity test compares its
# captured keys against the indexed source on the same held data.
_PRE_PROJECTION_KEYS = """
        target(unit, id) AS (
            SELECT unit, id FROM seed
            UNION
            SELECT parent.unit, parent.replaces FROM claim parent
            JOIN target t ON (parent.unit, parent.id) = (t.unit, t.id)
            WHERE parent.replaces IS NOT NULL
        ), revoked(unit, id) AS (
            SELECT unit, id FROM target
            UNION
            SELECT child.unit, child.id FROM claim child
            JOIN revoked r ON (child.unit, child.replaces) = (r.unit, r.id)
        )
"""


async def _graph_keys(
    conn: AsyncConnection, *, indexed: bool,
) -> tuple[tuple[str, str, str], ...]:
    key_query = _INDEXED_KEYS if indexed else _PRE_PROJECTION_KEYS
    rows = (await conn.execute(sa.text(f"""
        WITH RECURSIVE seed(unit, id) AS (
            SELECT unit, unnest(targets) FROM forget_request WHERE state = 'live'
            UNION SELECT unit, id FROM claim WHERE state = 'hidden'
        ), {key_query}, messages_denied(unit, id, media) AS (
            SELECT coalesce(m.unit, ''), m.id::text, m.media_json FROM messages m
                WHERE m.hidden_at IS NOT NULL OR m.state = 'hidden'
            UNION
            SELECT m.unit, m.id::text, m.media_json FROM messages m
            JOIN revoked r ON (m.unit, m.graph_id) = (r.unit, r.id)
            UNION
            SELECT r.unit, h.image->>'id', h.image->>'media_json' FROM revoked r
            JOIN row_history h ON h.table_name = 'messages'
              AND (h.image->>'unit', h.image->>'graph_id') = (r.unit, r.id)
        )
        SELECT unit, 'graph' AS key_kind, id AS key_value FROM revoked
        UNION SELECT unit, 'messages', id FROM messages_denied
        UNION SELECT r.unit, h.table_name, h.image->>'id' FROM revoked r
             JOIN row_history h ON h.table_name = ANY(:native_sources)
              AND (h.image->>'unit', h.image->>'graph_id') = (r.unit, r.id)
             WHERE h.image->>'id' IS NOT NULL
        UNION SELECT unit, 'media_objects', attachment->>'sha256' FROM messages_denied
             JOIN LATERAL jsonb_array_elements(coalesce(nullif(media, ''), '[]')::jsonb)
                 attachment ON jsonb_typeof(attachment) = 'object'
             WHERE attachment->>'sha256' IS NOT NULL
        ORDER BY 1, 2, 3 LIMIT :limit
    """), {"limit": _BOUND + 1, "native_sources": [*ITEM_SOURCES, *AGGREGATE_FAMILIES]})).all()  # noqa: S608
    if len(rows) > _BOUND or any(unit is None or not kind or not key for unit, kind, key in rows):
        raise RevocationsUnavailableError("the current revocation targets are incomplete")
    return tuple((str(row[0]), str(row[1]), str(row[2])) for row in rows)


async def restore_mark_in(conn: AsyncConnection) -> str | None:
    rows = GRAPH_RESTORE_REVOCATION.c
    value = await conn.scalar(sa.select(rows.key_value).where(
        rows.unit == "", rows.key_kind == _MARK,
    ))
    return None if value is None else str(json.loads(value)["digest"])


async def install_revocations_in(
    conn: AsyncConnection, overlay: RestoreRevocations, *, held_rows_loaded: bool = True,
) -> None:
    """Replace the restore overlay on a private target before content is read."""
    await conn.execute(sa.delete(GRAPH_RESTORE_REVOCATION))
    mark = json.dumps({"digest": overlay.digest, **overlay.mark.as_revocation_receipt()})
    await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION), [
        {"unit": unit, "key_kind": kind, "key_value": key}
        for unit, kind, key in (*overlay.keys, ("", _MARK, mark))
    ])
    await conn.execute(sa.delete(GRAPH_SEARCH).where(sa.func.nora_graph_revoked(
        GRAPH_SEARCH.c.unit, GRAPH_SEARCH.c.graph_id,
    )))
    # A media row is revoked by its bytes or its carrying message, not by its own graph id.
    media = MEDIA_ITEM.c
    await conn.execute(sa.delete(GRAPH_SEARCH).where(
        GRAPH_SEARCH.c.unit == media.unit, GRAPH_SEARCH.c.graph_id == media.graph_id,
        sa.or_(
            sa.func.nora_media_revoked(media.unit, media.sha256),
            sa.func.nora_graph_revoked(
                media.unit, media.graph_id, "messages", sa.cast(media.message_id, sa.Text),
            ),
        ),
    ))
    if held_rows_loaded:
        await install_rollup_revocations_in(conn, overlay)


async def install_rollup_revocations_in(conn: AsyncConnection, overlay: RestoreRevocations) -> None:
    """Apply the overlay to loaded rows that keep their own denials: readings and aggregates."""
    await _revoke_readings_in(conn, overlay)
    await conn.execute(sa.text("DELETE FROM graph_aggregate_revocation WHERE restored"))
    for unit, graph_id, native, at in overlay.rollup_inputs:
        await conn.execute(sa.text("""
            SELECT nora_mark_aggregate_target(:unit, :graph_id, :native, :at, true)
        """), {"unit": unit, "graph_id": graph_id, "native": native, "at": at})


async def _revoke_readings_in(conn: AsyncConnection, overlay: RestoreRevocations) -> None:
    denied = [dict(zip(("of_source", "of_scope", "of_ms"), json.loads(key), strict=True),
                   of_unit=unit)
              for unit, kind, key in overlay.keys if kind == _READING]
    # A target from before readings held their units is denied by its registrations.
    if not denied or not await _readings_hold_units(conn):
        return
    h = SOURCE_HEALTH.c
    unit = sa.bindparam("of_unit", type_=sa.Text)
    left = sa.func.array_remove(h.units, unit)
    await conn.execute(sa.update(SOURCE_HEALTH).where(
        h.source == sa.bindparam("of_source"), h.scope == sa.bindparam("of_scope"),
        h.at_ms == sa.bindparam("of_ms"),
        sa.or_(h.units.is_(None), unit == sa.any_(h.units)),
    ).values(units=left, revoked=sa.func.coalesce(sa.func.cardinality(left), 0) == 0), denied)


def graph_visible(table: NamedFromClause, *, unit: Any = None) -> sa.ColumnElement[bool]:
    """Guard a held or current native row even when it had no graph identity at the cut."""
    columns = table.c
    scope = columns.unit if unit is None else sa.func.coalesce(columns.unit, unit)
    native = table.original if isinstance(table, sa.Alias) else table
    source = native.name if isinstance(native, sa.Table) else table.name
    return ~sa.func.nora_graph_revoked(
        scope, columns.get("graph_id", sa.null()), source,
        sa.cast(columns.get("id", sa.null()), sa.Text),
    )


def visible_unregistered_row(table: sa.Table) -> sa.ColumnElement[bool]:
    """Reject native revocations in a scan restricted to rows without a graph ID."""
    overlay = GRAPH_RESTORE_REVOCATION.c
    row = table.c
    return ~sa.exists().where(
        overlay.key_kind == table.name, overlay.key_value == sa.cast(row.id, sa.Text),
        sa.or_(overlay.unit == row.unit, overlay.unit == "", row.unit.is_(None)),
    )


def visible_message_parent() -> sa.ColumnElement[bool]:
    """A touch can only refer to an existing, live and visible message."""
    message = MESSAGES.c
    return sa.and_(message.id.is_not(None), message.state == "live", message.hidden_at.is_(None),
                   graph_visible(MESSAGES))


def visible_media(sha256: Any = None, *, unit: Any = None) -> sa.ColumnElement[bool]:
    key = MEDIA_OBJECTS.c.sha256 if sha256 is None else sha256
    return ~_media_revoked(unit, key)


def _media_revoked(unit: Any, digest: Any) -> sa.ColumnElement[bool]:
    return sa.func.nora_media_revoked(unit, digest)


def revoked_media_in(source: sa.FromClause, unit: str) -> sa.ColumnElement[Any]:
    """Project revoked digests in the caller's transcript statement."""
    digests = sa.func.nora_attachment_digests(source.c.media_json).column_valued("digest")
    return sa.select(sa.func.array_agg(digests)).where(
        _media_revoked(unit, digests),
    ).correlate(source).scalar_subquery()


async def revoked_media_digests(
    conn: AsyncConnection, *, unit: str, digests: tuple[str, ...],
) -> frozenset[str]:
    if not digests:
        return frozenset()
    keys = sa.bindparam("digests", type_=sa.ARRAY(sa.Text))
    digest = sa.func.unnest(keys).column_valued("digest")
    rows = await conn.scalars(sa.select(digest).where(_media_revoked(unit, digest)),
                              {"digests": list(digests)})
    return frozenset(rows)
