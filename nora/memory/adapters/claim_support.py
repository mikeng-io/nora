"""Recompute a claim's support from its visible cited evidence."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.time_text import ZONE
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import CLAIM, CLAIM_SUPPORT, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph, visible_to_reads
from nora.infra.sql.graph_revocations import lock_claim_unit, visible_media
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.domain.registration import ITEM_SOURCES

_SCOPE = ("excluded_identities", "exposure", "lineage")
_PRESENCE = ("presence_stays", "presence_trips")
_DERIVED = (*_PRESENCE, "graph_exchange", "media_item")
_SOURCES = (*ITEM_SOURCES, *_PRESENCE, "graph_exchange")
_NIGHT_END = timedelta(hours=5)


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
        occasions = {(row["at"].astimezone(self._zone) - _NIGHT_END).date() for row in evidence}
        last = max((row["at"] for row in evidence), default=None)
        planes = await self._graph.aggregate_planes(
            conn, CLAIM_SUPPORT, unit=unit, key=(claim_id,), occurred_at=last,
            asserted_at=at, room=parent["origin_room"],
            identities=(identity for identity in parent["identities"] if identity is not None),
            inputs=(parent, *evidence), minimum="internal",
        )
        values = {**planes, "support_count": len(occasions), "last_evidenced_at": last}
        stmt = insert(CLAIM_SUPPORT).values(claim_id=claim_id, **values)
        await conn.execute(stmt.on_conflict_do_update(
            index_elements=[CLAIM_SUPPORT.c.claim_id, CLAIM_SUPPORT.c.unit],
            set_={key: stmt.excluded[key] for key in values},
        ))
        return len(occasions)

    async def rebuild_revoked(
        self, conn: AsyncConnection, *, unit: str, targets: Sequence[str], at: datetime,
    ) -> None:
        """Recount direct and derived citations affected by an evidence revocation."""
        edge = EDGE.c
        affected: list[sa.ColumnElement[bool]] = [edge.dst_id.in_(targets), edge.id.in_(targets)]
        for source in _DERIVED:
            table = METADATA.tables[source]
            c = table.c
            affected.append(sa.exists(sa.select(c.graph_id).where(
                c.unit == unit, c.graph_id == edge.dst_id,
                sa.or_(c.state != "live", _derived_revoked(source)),
            )))
        claim = CLAIM.c
        claims = await conn.scalars(sa.select(edge.src_id).join(
            CLAIM, (claim.unit == edge.unit) & (claim.id == edge.src_id),
        ).distinct().where(
            edge.unit == unit, edge.type == "cites", edge.state == "live", sa.or_(*affected),
            claim.state.in_(("live", "awaiting_weighing")),
        ).order_by(edge.src_id))
        for claim_id in claims:
            await self.rebuild(unit=unit, claim_id=claim_id, at=at, conn=conn)


def _derived_revoked(source: str) -> sa.ColumnElement[bool]:
    table = METADATA.tables[source]
    c = table.c
    if source in _PRESENCE:
        return aggregate_unavailable(table)
    if source == "graph_exchange":
        return sa.func.nora_exchange_revoked(c.unit, sa.func.to_jsonb(c.members))
    m = MESSAGES.c
    return ~visible_media(c.sha256, unit=c.unit) | sa.exists(sa.select(m.graph_id).where(
        m.id == c.message_id, sa.func.nora_graph_revoked(m.unit, m.graph_id),
    ))


async def _cited_evidence(conn: AsyncConnection, unit: str, claim_id: str) -> list[RowData]:
    edge, registered = EDGE.c, REGISTRY.c
    targets = await conn.execute(sa.select(registered.table_name, edge.dst_id).join(
        REGISTRY, (registered.unit == edge.unit) & (registered.id == edge.dst_id),
    ).where(
        edge.unit == unit, edge.src_id == claim_id, edge.type == "cites", edge.state == "live",
        visible_to_reads(EDGE), registered.state == "live",
        registered.table_name.in_(_SOURCES),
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
            *((~_derived_revoked(source),) if source in _DERIVED else ()),
        ).order_by(c.graph_id))
        evidence.extend(rows.mappings())
    return evidence
