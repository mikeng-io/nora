"""Retain the graph endpoints when source rows and their cascade children expire."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import ChangeKind, media_lost
from nora.infra.sql import memory_index
from nora.infra.sql.attachment_notices import tell_files
from nora.infra.sql.cognitive_graph_schema import EXPIRED_COVERAGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.infra.sql.gallery_notices import holds_any, tell_media, text_array
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.schema import MESSAGES, METADATA, SOCIAL_ITEM, SOURCE_HEALTH
from nora.infra.sql.schema_source_health import SOURCE_HEALTH_STRETCH
from nora.infra.sql.source_coverage import epoch_millis
from nora.memory import ITEM_SOURCES, PROTECTED_ITEM_SOURCES

log = logging.getLogger(__name__)

_BATCH = 500
_Item = tuple[sa.Table, sa.RowMapping]
EvidenceRevoked = Callable[[AsyncConnection, str, Sequence[str], datetime], Awaitable[None]]


def expired_between(
    unit: str, start: datetime, end: datetime | sa.ColumnElement[datetime], *,
    sources: Iterable[str] | None = None, identities: Sequence[str] | None = None,
) -> sa.ColumnElement[bool]:
    c = EXPIRED_COVERAGE.c
    query = sa.exists().where(c.unit == unit, c["from"] <= end, c["to"] >= start)
    if sources is not None:
        query = query.where(c.source.in_(sources))
    if identities is not None:
        query = query.where(sa.or_(c.identity.is_(None), c.identity.in_(identities)))
    return query


def older_than(table: sa.Table, now: datetime, days: int) -> sa.ColumnElement[bool]:
    return sa.func.coalesce(table.c.occurred_at, table.c.asserted_at) < now - timedelta(days=days)


async def _tell_of_its_pictures(conn: AsyncConnection, message_id: int) -> None:
    """A post that holds a hidden message's picture is shown with it no more."""
    c = MESSAGES.c
    digest = sa.func.nora_attachment_digests(c.media_json).column_valued("digest")
    carried = sa.select(sa.func.array_agg(digest)).correlate(MESSAGES).scalar_subquery()
    row = (await conn.execute(sa.select(c.unit, carried.label("carried")).where(
        c.id == message_id, c.hidden_at.is_(None)))).one_or_none()
    if row is not None and row.carried:
        await tell_media(conn, media_lost, SOCIAL_ITEM.c.unit == row.unit,
                         holds_any(text_array(row.carried)))


async def hide_message_in(
    conn: AsyncConnection, message_id: int, now_ms: int, *,
    exchanges: SqlExchanges | None, on_evidence_revoked: EvidenceRevoked | None,
    metrics: Any = None,
) -> bool:
    """Withdraw a registered message and refresh derived reads in the same transaction."""
    c = MESSAGES.c
    scope = None
    if on_evidence_revoked is not None:
        scope = (await conn.execute(sa.select(c.unit, c.graph_id).where(
            c.id == message_id, c.unit.is_not(None), c.graph_id.is_not(None),
            c.hidden_at.is_(None),
        ))).one_or_none()
        if scope is not None:
            await lock_claim_unit(conn, scope.unit)
    if exchanges is not None:
        await exchanges.lock_message(conn, message_id)
    await _tell_of_its_pictures(conn, message_id)
    await tell_files(conn, ChangeKind.ACCESS_CHANGED, c.id == message_id)
    hidden = await conn.scalar(sa.update(MESSAGES).where(
        c.id == message_id, c.hidden_at.is_(None),
    ).values(hidden_at=now_ms).returning(c.id))
    if hidden is None:
        return False
    # Not strict: a fault in the old index must not leave the message in sight.
    await memory_index.drop(conn, "message", [message_id], metrics=metrics)
    if exchanges is not None:
        await exchanges.refresh_message(conn, message_id)
    if on_evidence_revoked is not None and scope is not None:
        await on_evidence_revoked(
            conn, scope.unit, (scope.graph_id,), datetime.fromtimestamp(now_ms / 1000, UTC),
        )
    return True


def _key_match(
    columns: Sequence[sa.Column[Any]], rows: Sequence[sa.RowMapping],
) -> sa.ColumnElement[bool]:
    if len(columns) == 1:
        return columns[0].in_([row[columns[0].key] for row in rows])
    return sa.tuple_(*columns).in_([tuple(row[c.key] for c in columns) for row in rows])


async def _lock_message_rooms(conn: AsyncConnection, ids: list[int]) -> None:
    m = MESSAGES.c
    rooms = (await conn.execute(sa.select(m.unit, m.platform, m.conversation_id).where(
        m.id.in_(ids), m.unit.is_not(None),
    ).distinct().order_by(m.unit, m.platform, m.conversation_id))).all()
    for unit, platform, conversation in rooms:
        await SqlExchanges.lock(conn, (unit, platform, conversation))


async def _lock_candidates(
    conn: AsyncConnection, table: sa.Table, where: Sequence[sa.ColumnElement[bool]],
    limit: int | None,
) -> list[sa.RowMapping]:
    c = table.c
    pk = tuple(table.primary_key)
    candidates = (await conn.execute(
        sa.select(*pk, c.graph_id, c.unit).where(*where).order_by(*pk).limit(limit),
    )).mappings().all()
    if table is MESSAGES:
        await _lock_message_rooms(conn, [row["id"] for row in candidates])
    # A source upsert registers first. Use the same lock order and recheck
    # the expiry predicate in case the source was refreshed while we waited.
    registry = REGISTRY.c
    keys = sorted({(row["graph_id"], row["unit"]) for row in candidates if row["graph_id"]})
    for key_group in batched(keys, _BATCH):
        await conn.execute(sa.select(registry.id).where(
            sa.tuple_(registry.id, registry.unit).in_(key_group),
        ).order_by(registry.id, registry.unit).with_for_update(key_share=True))
    rows: list[sa.RowMapping] = []
    for candidate_group in batched(candidates, _BATCH):
        identities = {
            tuple(row[col.key] for col in pk): (row["graph_id"], row["unit"])
            for row in candidate_group
        }
        locked = (await conn.execute(
            sa.select(table).where(*where, _key_match(pk, candidate_group))
            .order_by(*pk).with_for_update(),
        )).mappings()
        rows.extend(row for row in locked if identities[
            tuple(row[col.key] for col in pk)
        ] == (row["graph_id"], row["unit"]))
    return rows


async def _cascade_items(
    conn: AsyncConnection, parent: sa.Table, rows: Sequence[sa.RowMapping],
) -> list[_Item]:
    items: list[_Item] = []
    for name in ITEM_SOURCES:
        table = METADATA.tables[name]
        for fk in table.foreign_key_constraints:
            if fk.referred_table is not parent or fk.ondelete != "CASCADE":
                continue
            for group in batched(rows, _BATCH):
                cols = tuple(fk.columns)
                keys = [tuple(row[e.column.key] for e in fk.elements) for row in group]
                children = (await conn.execute(
                    sa.select(table).where(sa.tuple_(*cols).in_(keys)).with_for_update(),
                )).mappings().all()
                items.extend((table, row) for row in children)
                items.extend(await _cascade_items(conn, table, children))
    return items


async def _mark_expired(conn: AsyncConnection, items: Iterable[_Item]) -> None:
    registry = [
        {
            "item_id": row["graph_id"], "item_unit": row["unit"], "item_time": row["occurred_at"],
            "item_hash": content_digest(table.name, row),
        }
        for table, row in items if row["unit"] is not None
    ]
    if registry:
        await conn.execute(sa.update(REGISTRY).where(
            REGISTRY.c.id == sa.bindparam("item_id"), REGISTRY.c.unit == sa.bindparam("item_unit"),
        ).values(
            state="tombstoned", occurred_at=sa.bindparam("item_time"),
            content_hash=sa.bindparam("item_hash"), tombstoned_at=sa.func.now(),
        ), registry)


async def _record_coverage(conn: AsyncConnection, items: Iterable[_Item]) -> None:
    coverage: dict[tuple[str, str, str | None], tuple[datetime, datetime]] = {}
    for table, row in items:
        if row["unit"] is None or table.name not in ITEM_SOURCES:
            continue
        # A source with no occurrence can only put its coverage at observation time.
        at = row["occurred_at"] or row["asserted_at"]
        for identity in row["identities"] or (None,):
            key = row["unit"], table.name, identity
            first, last = coverage.get(key, (at, at))
            coverage[key] = min(first, at), max(last, at)
    if coverage:
        await conn.execute(sa.insert(EXPIRED_COVERAGE), [
            {"unit": unit, "source": source, "identity": identity, "from": first, "to": last}
            for (unit, source, identity), (first, last) in coverage.items()
        ])


async def tombstone_items(
    conn: AsyncConnection, table: sa.Table, *where: sa.ColumnElement[bool],
    limit: int | None = None, metrics: Any = None, skip_blocked: bool = False,
) -> list[sa.RowMapping]:
    """Remove the selected source rows within the caller's transaction."""
    if table.name in PROTECTED_ITEM_SOURCES:
        raise ValueError(f"protected item source: {table.name}")
    rows = await _lock_candidates(conn, table, where, limit)
    if table is SOCIAL_ITEM and rows:
        ids = text_array([row["graph_id"] for row in rows if row["graph_id"]])
        await tell_media(conn, media_lost, SOCIAL_ITEM.c.graph_id == sa.any_(ids))
    if table is MESSAGES and rows:
        for group in batched([row["id"] for row in rows], _BATCH):
            await tell_files(conn, ChangeKind.ACCESS_CHANGED, MESSAGES.c.id.in_(group))
    primary_key = tuple(table.primary_key)
    removed = []
    expired = []
    for row in rows:
        try:
            async with conn.begin_nested():
                items = [(table, row), *await _cascade_items(conn, table, [row])]
                await _mark_expired(conn, items)
                if table.name == "messages":
                    await memory_index.drop(
                        conn, "message", [row["id"]], metrics=metrics, strict=True,
                    )
                elif table.name == "social_item":
                    source_id = memory_index.social_source_id(row["network"], row["item_id"])
                    await memory_index.drop(
                        conn, "social", [source_id], metrics=metrics, strict=True,
                    )
                await conn.execute(sa.delete(table).where(_key_match(primary_key, [row])))
        except sa.exc.IntegrityError as exc:
            if not skip_blocked or getattr(exc.orig, "sqlstate", None) != "23503":
                raise
            key = tuple(row[column.key] for column in primary_key)
            log.warning("prune skipped %s item key=%r because of a foreign key", table.name, key)
            if metrics is not None:
                metrics.inc("nora_errors_total", stage="prune")
            continue
        removed.append(row)
        expired.extend(items)
    await _record_coverage(conn, expired)
    if table is MESSAGES:
        exchanges = SqlExchanges()
        await exchanges.refresh_removed(conn, removed)
    return removed


async def _expire_readings(conn: AsyncConnection, now: datetime, days: int) -> int:
    """Delete expired readings, and record for each admitted unit what coverage was lost."""
    h = SOURCE_HEALTH.c
    # The gap is taken from exactly the rows removed.
    gone = sa.delete(SOURCE_HEALTH).where(
        h.at_ms < epoch_millis(now - timedelta(days=days)),
    ).returning(h.at_ms, h.units).cte("gone")
    # What was told of them goes too: a stretch over the horizon begins at its first reading left.
    s, horizon = SOURCE_HEALTH_STRETCH.c, epoch_millis(now - timedelta(days=days))
    await conn.execute(sa.delete(SOURCE_HEALTH_STRETCH).where(s.until_ms < horizon))
    first = sa.select(sa.func.min(h.at_ms)).where(
        h.source == s.source, h.scope == s.scope, h.at_ms >= horizon).scalar_subquery()
    await conn.execute(sa.update(SOURCE_HEALTH_STRETCH).where(
        s.from_ms < horizon).values(from_ms=sa.func.coalesce(first, horizon)))
    unit = sa.func.unnest(gone.c.units).table_valued("unit").render_derived()
    at = sa.func.to_timestamp(sa.cast(gone.c.at_ms, sa.Numeric) / 1000)
    removed = sa.select(sa.func.count()).select_from(gone).scalar_subquery()
    lost = (await conn.execute(sa.select(
        unit.c.unit, sa.func.min(at).label("start"), sa.func.max(at).label("end"),
        removed.label("removed"),
    ).select_from(gone.outerjoin(unit, sa.true())).group_by(unit.c.unit))).all()
    if gaps := [{"unit": row.unit, "source": SOURCE_HEALTH.name, "from": row.start, "to": row.end}
                for row in lost if row.unit is not None]:
        await conn.execute(sa.insert(EXPIRED_COVERAGE), gaps)
    return int(lost[0].removed) if lost else 0


async def prune_sources(
    engine: AsyncEngine, horizons: Mapping[str, int], keep_messages: int | None, *,
    now: datetime, metrics: Any = None,
) -> int:
    pruned = 0
    for source, days in horizons.items():
        table = METADATA.tables[source]
        async with engine.begin() as conn:
            if table is SOURCE_HEALTH:
                pruned += await _expire_readings(conn, now, days)
                continue
            rows = await tombstone_items(
                conn, table, older_than(table, now, days), metrics=metrics, skip_blocked=True,
            )
            pruned += len(rows)
    if keep_messages is None:
        return pruned
    m = MESSAGES.c
    ranked = sa.select(
        m.id,
        sa.func.row_number().over(
            partition_by=m.conversation_id, order_by=[m.ts.desc(), m.id.desc()],
        ).label("rank"),
    ).subquery()
    doomed = sa.select(ranked.c.id).where(ranked.c.rank > keep_messages)
    async with engine.begin() as conn:
        rows = await tombstone_items(
            conn, MESSAGES, m.id.in_(doomed), metrics=metrics, skip_blocked=True,
        )
    return pruned + len(rows)
