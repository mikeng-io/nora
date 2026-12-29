"""Recompute a claim's support from its visible cited evidence."""

from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.time_text import ZONE
from nora.infra.sql.cognitive_graph_schema import CLAIM, CLAIM_SUPPORT, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph, visible_to_reads
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.graph_writes import unlink_withdrawn
from nora.infra.sql.schema import METADATA
from nora.memory.adapters.support_revocation import claims_citing_revoked, derived_revoked
from nora.memory.domain.graph import tally_claim_support
from nora.memory.domain.registration import CLAIM_SUPPORT_SOURCES, DERIVED_SUPPORT_SOURCES

_SCOPE = ("exposure", "lineage")


class SqlClaimSupport:
    def __init__(
        self, engine: AsyncEngine, graph: SqlCognitiveGraph, *, timezone: str = ZONE,
    ) -> None:
        self._engine = engine
        self._graph = graph
        self._zone = ZoneInfo(timezone)

    async def rebuild(
        self, *, unit: str, claim_id: str, at: datetime, conn: AsyncConnection | None = None,
    ) -> int | None:
        """Rebuild one live head within the claim write or a standalone transaction."""
        if conn is None:
            async with self._engine.begin() as transaction:
                await lock_claim_unit(transaction, unit)
                return await self.rebuild(unit=unit, claim_id=claim_id, at=at, conn=transaction)

        claim = CLAIM.c
        parent = (await conn.execute(sa.select(
            claim.identities, claim.origin_room, *(claim[key] for key in _SCOPE),
        ).where(
            claim.unit == unit, claim.id == claim_id,
            claim.state.in_(("live", "awaiting_weighing")), visible_to_reads(CLAIM),
        ))).mappings().one_or_none()
        if parent is None:
            return None
        evidence = await _cited_evidence(conn, unit, claim_id)
        count, last = tally_claim_support([row["at"] for row in evidence], self._zone)
        planes = await self._graph.aggregate_planes(
            conn, CLAIM_SUPPORT, unit=unit, key=(claim_id,), occurred_at=last,
            asserted_at=at, room=parent["origin_room"],
            identities=(identity for identity in parent["identities"] if identity is not None),
            inputs=(parent, *evidence), minimum="internal",
        )
        values = {**planes, "support_count": count, "last_evidenced_at": last}
        stmt = insert(CLAIM_SUPPORT).values(claim_id=claim_id, **values)
        await conn.execute(stmt.on_conflict_do_update(
            index_elements=[CLAIM_SUPPORT.c.claim_id, CLAIM_SUPPORT.c.unit],
            set_={key: stmt.excluded[key] for key in values},
        ))
        return count

    async def rebuild_revoked(
        self, conn: AsyncConnection, unit: str, targets: Sequence[str], at: datetime,
    ) -> None:
        """Recount what cites withdrawn evidence, and take back what it named."""
        for claim_id in await claims_citing_revoked(conn, unit, targets):
            await self.rebuild(unit=unit, claim_id=claim_id, at=at, conn=conn)
        await unlink_withdrawn(conn, unit, targets)


async def _cited_evidence(conn: AsyncConnection, unit: str, claim_id: str) -> list[RowData]:
    edge, registered = EDGE.c, REGISTRY.c
    targets = await conn.execute(sa.select(registered.table_name, edge.dst_id).join(
        REGISTRY, (registered.unit == edge.unit) & (registered.id == edge.dst_id),
    ).where(
        edge.unit == unit, edge.src_id == claim_id, edge.type == "cites", edge.state == "live",
        visible_to_reads(EDGE), registered.state == "live",
        registered.table_name.in_(CLAIM_SUPPORT_SOURCES),
    ).distinct())
    sources: dict[str, list[str]] = {}
    for source, key in targets:
        sources.setdefault(source, []).append(key)
    evidence: list[RowData] = []
    for source, keys in sorted(sources.items()):
        table = METADATA.tables[source]
        c = table.c
        at = sa.func.coalesce(c.occurred_at, c.asserted_at)
        rows = await conn.execute(sa.select(at.label("at"), *(c[key] for key in _SCOPE)).where(
            c.unit == unit, c.graph_id.in_(keys), c.state == "live", visible_to_reads(table),
            *((~derived_revoked(source),) if source in DERIVED_SUPPORT_SOURCES else ()),
        ).order_by(c.graph_id))
        evidence.extend(rows.mappings())
    return evidence
