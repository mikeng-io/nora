"""Settle on the imported graph what production withdrew since the finished copy was made.

It runs once after the import and writes in one transaction with history on, so that every hidden
claim keeps its earlier versions and the triggers keep the overlays and search in step.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.time_text import ZONE
from nora.infra.sql.aggregate_revocations import backfill_aggregate_revocations
from nora.infra.sql.claim_revocation_prepare import backfill_claim_revocations
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_CLAIM_REVOCATION,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, content_digest
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.media_revocation_prepare import backfill_media_revocations
from nora.infra.sql.migrations_runner import head_revision
from nora.infra.sql.schema import PROFILE_DISPUTE
from nora.memory.adapters.claim_support import SqlClaimSupport
from nora.memory.adapters.cutover_evidence import (
    Key,
    ProductionChanges,
    collect_pruned_readings,
    compare_items,
    evidence_standing,
    record_expired_coverage,
    withdraw_in_copy,
)
from nora.memory.adapters.cutover_import import check_head
from nora.memory.adapters.cutover_import_io import chunks, keyset_batches
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.cutover_withdrawal import (
    GraphNode,
    ListedItem,
    Rulings,
    Standing,
    plan_withdrawals,
)

_CHUNK = 2_000
_GROUNDS = ("cites", "draws_on", "rests_on", "grades")


@dataclass(frozen=True, slots=True)
class UnitScope:
    """Who and which rooms a unit has under production's policy and identity at the stop."""

    people: frozenset[str]
    rooms: frozenset[str]


@dataclass(frozen=True, slots=True)
class WithdrawalReport:
    """Counts, and the cases still waiting for the operator. The proof fails while one waits."""

    evidence: Mapping[Standing, int]
    hidden_claims: int
    tombstoned_intentions: int
    tombstoned_topics: int
    recounted_claims: int
    coverage_rows: int
    listed: tuple[ListedItem, ...]
    unruled: tuple[ListedItem, ...]
    unused_rulings: tuple[ListedItem, ...]


async def rebuild_revocation_overlays(engine: AsyncEngine) -> None:
    """Fill the overlays the import left empty, because its setting silences their triggers."""
    await backfill_claim_revocations(engine)
    await backfill_media_revocations(engine)
    await backfill_aggregate_revocations(engine)


async def settle_withdrawals(
    source_engine: AsyncEngine, target_engine: AsyncEngine, *,
    stop: datetime, horizon_days: Mapping[str, int], scopes: Mapping[str, UnitScope],
    translations: Collection[Key], rulings: Rulings | None = None, timezone: str = ZONE,
) -> WithdrawalReport:
    """Hide, list or recount what production's withdrawals reach in the imported graph.

    `translations` are the copies the import paired with production's: without them each looks lost.
    """
    rulings = rulings or Rulings()
    await rebuild_revocation_overlays(target_engine)
    graph = SqlCognitiveGraph(target_engine)
    support = SqlClaimSupport(target_engine, graph, timezone=timezone)
    evidence: Counter[Standing] = Counter()
    hidden = tombstoned = topics = recounted = 0
    # The finished copy is written only to trace, in a transaction that always rolls back.
    async with source_engine.connect() as raw_source:
        source = await raw_source.execution_options(isolation_level="REPEATABLE READ")
        sequences = await _sequences(source)
        try:
            async with target_engine.begin() as target:
                head = head_revision()
                await check_head(source, head, "source")
                await check_head(target, head, "target")
                changes = await compare_items(
                    source, target, stop=stop, horizon_days=horizon_days,
                    translations=translations, rulings=rulings,
                )
                await collect_pruned_readings(source, target, changes)
                await withdraw_in_copy(source, changes)
                listed = set(changes.listed)
                disputes = await _new_disputes(source, target)
                listed.update(disputes)
                reached = _disputed_claims(disputes, rulings)
                units = await target.scalars(sa.union(
                    sa.select(CLAIM.c.unit), sa.select(INTENTION.c.unit), sa.select(ENTITY.c.unit),
                ).order_by("unit"))
                for unit in list(units):
                    await lock_claim_unit(target, unit)
                    result = await _settle_unit(
                        source, target, graph, support, unit, changes, rulings,
                        disputed=reached.pop(unit, set()), scope=scopes.get(unit), at=stop,
                    )
                    evidence.update(result.standing)
                    listed.update(result.listed)
                    hidden += result.hidden
                    tombstoned += result.tombstoned
                    topics += result.topics
                    recounted += result.recounted
                _require_known(reached)
                listed.update(changes.listed)
                coverage = await record_expired_coverage(target, changes)
        finally:
            await source.rollback()
            await _restore_sequences(source, sequences)
    ruled = set(rulings.verdicts) | set(rulings.disputes)
    return WithdrawalReport(
        dict(evidence), hidden, tombstoned, topics, recounted, coverage, tuple(sorted(listed)),
        tuple(sorted(listed - ruled)), tuple(sorted(ruled - listed)),
    )


async def _sequences(conn: AsyncConnection) -> dict[str, int | None]:
    """Where each sequence of the finished copy stands. A rollback doesn't move one back."""
    rows = await conn.execute(sa.text(
        "SELECT format('%I.%I', schemaname, sequencename), last_value FROM pg_sequences",
    ))
    positions: dict[str, int | None] = dict(rows.tuples().all())
    await conn.rollback()
    return positions


async def _restore_sequences(conn: AsyncConnection, positions: Mapping[str, int | None]) -> None:
    """Put back each sequence the trace moved, so the finished copy is left as it was."""
    now = await _sequences(conn)
    for name, position in sorted(positions.items()):
        if now.get(name) == position:
            continue
        await conn.execute(sa.text(
            "SELECT CASE WHEN CAST(:at AS bigint) IS NULL "
            "THEN setval(CAST(:name AS regclass), s.start_value, false) "
            "ELSE setval(CAST(:name AS regclass), CAST(:at AS bigint), true) END "
            "FROM pg_sequences s WHERE format('%I.%I', s.schemaname, s.sequencename) = :label",
        ), {"name": name, "label": name, "at": position})
    await conn.commit()


@dataclass(frozen=True, slots=True)
class _UnitResult:
    standing: Counter[Standing]
    listed: tuple[ListedItem, ...]
    hidden: int
    tombstoned: int
    topics: int
    recounted: int


@dataclass(frozen=True, slots=True)
class _Scoped:
    """Where a row belongs: the people it is about, and its room."""

    id: str
    identities: frozenset[str]
    room: str | None


async def _settle_unit(
    source: AsyncConnection, target: AsyncConnection, graph: SqlCognitiveGraph,
    support: SqlClaimSupport, unit: str, changes: ProductionChanges, rulings: Rulings, *,
    disputed: set[str], scope: UnitScope | None, at: datetime,
) -> _UnitResult:
    cites, rests = await _grounds(target, unit)
    revoked = set(await target.scalars(sa.select(GRAPH_CLAIM_REVOCATION.c.graph_id).where(
        GRAPH_CLAIM_REVOCATION.c.unit == unit,
    )))
    claims, claim_scopes = await _nodes(target, CLAIM, unit, cites, rests, revoked)
    intentions, intention_scopes = await _nodes(target, INTENTION, unit, cites, rests, set())
    topics, topic_scopes = await _nodes(
        target, ENTITY, unit, {}, await _topic_ground(target, unit, cites), set(),
    )
    _require_known({unit: disputed - {node.id for node in claims}})
    moved, withdrawn = _out_of_scope(
        unit, (*claim_scopes, *intention_scopes, *topic_scopes), scope, rulings,
    )
    tables = await _evidence_tables(target, unit, {
        ref for node in (*claims, *intentions, *topics) for ref in node.cites | node.rests
    })
    standing = await evidence_standing(source, target, unit, tables, changes, rulings)
    plan = plan_withdrawals(
        unit, claims=claims, intentions=intentions, topics=topics, standing=standing,
        withdrawn=withdrawn | disputed, rulings=rulings,
    )
    for chunk in chunks(plan.hide_claims, _CHUNK):
        await target.execute(sa.update(CLAIM).where(
            CLAIM.c.unit == unit, CLAIM.c.id.in_(chunk), CLAIM.c.state.not_in(
                ("hidden", "tombstoned"),
            ),
        ).values(state="hidden"))
    for table, ids in (
        (INTENTION, plan.tombstone_intentions), (ENTITY, plan.tombstone_topics),
    ):
        for row_id in ids:
            row = (await target.execute(sa.select(table).where(
                table.c.unit == unit, table.c.id == row_id,
            ))).mappings().one()
            await graph.tombstone_in(
                target, table, row_id=row_id, unit=unit,
                content_hash=content_digest(table.name, row),
            )
    for claim_id in plan.recount_claims:
        await support.rebuild(unit=unit, claim_id=claim_id, at=at, conn=target)
    return _UnitResult(
        Counter(standing.values()), (*moved, *plan.listed), len(plan.hide_claims),
        len(plan.tombstone_intentions), len(plan.tombstone_topics), len(plan.recount_claims),
    )


async def _grounds(
    target: AsyncConnection, unit: str,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    e = EDGE.c
    cites: dict[str, set[str]] = defaultdict(set)
    rests: dict[str, set[str]] = defaultdict(set)
    async for batch in keyset_batches(
        target, EDGE, columns=[e.id, e.unit, e.type, e.src_id, e.dst_id],
        where=sa.and_(e.unit == unit, e.state == "live", e.type.in_(_GROUNDS)),
    ):
        for row in batch:
            (cites if row["type"] == "cites" else rests)[row["src_id"]].add(row["dst_id"])
    return cites, rests


async def _topic_ground(
    target: AsyncConnection, unit: str, cites: Mapping[str, set[str]],
) -> dict[str, set[str]]:
    """What each topic a model named cites, and what is about it. Pointers name no evidence."""
    e, t = EDGE.c, ENTITY.c
    ground = defaultdict(set, {source: set(refs) for source, refs in cites.items()})
    async for batch in keyset_batches(
        target, EDGE, columns=[e.id, e.unit, e.src_id, e.dst_id],
        where=sa.and_(
            e.unit == unit, e.state == "live", e.type == "about",
            sa.exists().where(t.unit == e.unit, t.id == e.dst_id, t.pointer_kind.is_(None)),
        ),
    ):
        for row in batch:
            ground[row["dst_id"]].add(row["src_id"])
    return ground


async def _nodes(
    target: AsyncConnection, table: sa.Table, unit: str, cites: Mapping[str, set[str]],
    rests: Mapping[str, set[str]], revoked: set[str],
) -> tuple[list[GraphNode], list[_Scoped]]:
    c = table.c
    nodes: list[GraphNode] = []
    scopes: list[_Scoped] = []
    where = c.unit == unit
    if table is ENTITY:
        where = where & c.pointer_kind.is_(None)
    async for batch in keyset_batches(
        target, table, where=where,
        columns=[c.id, c.unit, c.state, c.replaces, c.identities, c.origin_room],
    ):
        for row in batch:
            state = row["state"]
            if row["id"] in revoked and state != "tombstoned":
                state = "hidden"
            nodes.append(GraphNode(
                row["id"], state, row["replaces"], frozenset(cites.get(row["id"], ())),
                frozenset(rests.get(row["id"], ())),
            ))
            if state not in ("hidden", "tombstoned"):
                scopes.append(_Scoped(
                    row["id"], frozenset(row["identities"] or ()), row["origin_room"],
                ))
    return nodes, scopes


async def _evidence_tables(
    target: AsyncConnection, unit: str, cited: set[str],
) -> dict[str, str]:
    """Name each item's and aggregate's table. A cited topic or pointer is no evidence."""
    r = REGISTRY.c
    out: dict[str, str] = {}
    for chunk in chunks(sorted(cited), _CHUNK):
        rows = await target.execute(sa.select(r.id, r.table_name).where(
            r.unit == unit, r.id.in_(chunk), r.kind.in_(("item", "aggregate")),
        ))
        out.update({row.id: row.table_name or "" for row in rows})
    return out


def _out_of_scope(
    unit: str, rows: Iterable[_Scoped], scope: UnitScope | None, rulings: Rulings,
) -> tuple[list[ListedItem], set[str]]:
    """List each person and room the unit no longer has, and what a ruling on them withdraws."""
    scope = scope or UnitScope(frozenset(), frozenset())
    listed: set[ListedItem] = set()
    withdrawn: set[str] = set()
    for row in rows:
        items = [ListedItem("person", unit, p) for p in row.identities - scope.people]
        if row.room is not None and row.room not in scope.rooms:
            items.append(ListedItem("room", unit, row.room))
        listed.update(items)
        if any(rulings.verdicts.get(item) == "withdrawn" for item in items):
            withdrawn.add(row.id)
    return sorted(listed), withdrawn


async def _new_disputes(
    source: AsyncConnection, target: AsyncConnection,
) -> dict[ListedItem, None]:
    """List production's disputes and forget requests that the finished copy doesn't have."""
    c = PROFILE_DISPUTE.c
    out: dict[ListedItem, None] = {}
    async for batch in keyset_batches(target, PROFILE_DISPUTE, columns=[c.id, c.unit]):
        known = set(await source.scalars(
            sa.select(c.id).where(c.id.in_([row["id"] for row in batch])),
        ))
        out.update(dict.fromkeys(
            ListedItem("dispute", row["unit"], str(row["id"]))
            for row in batch if row["id"] not in known
        ))
    return out


def _disputed_claims(
    disputes: Collection[ListedItem], rulings: Rulings,
) -> dict[str, set[str]]:
    reached: dict[str, set[str]] = defaultdict(set)
    for item, claim_ids in rulings.disputes.items():
        if item in disputes and claim_ids:
            reached[item.unit].update(claim_ids)
    return reached


def _require_known(missing: Mapping[str, set[str]]) -> None:
    unknown = sorted(f"claim:{unit}:{ref}" for unit, refs in missing.items() for ref in refs)
    if unknown:
        raise GraphImportError(
            "unknown_claim", f"{len(unknown)} ruled claim(s) aren't in the unit",
            details=tuple(unknown),
        )
