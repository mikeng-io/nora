"""Resolve typed conditions to the health sources and recorded items that can witness them."""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import ROW, Lineage, split_room
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    NORA_ACT,
)
from nora.infra.sql.cognitive_graph_store import RowData
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.presence import fixes_at_clock
from nora.infra.sql.schema import (
    METADATA,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    ROLLUP_BUILD,
    SOCIAL_ITEM,
    SOCIAL_POLL,
)
from nora.memory.domain.act_executors import executor_health_platform
from nora.memory.domain.conditions import (
    ActEvent,
    ConditionValue,
    IdentityEvent,
    ItemMatch,
    OwnDelivery,
)
from nora.memory.domain.registration import AGGREGATE_FAMILIES

Source = tuple[str, str]
#: Someone last recorded longer ago is no longer recorded. Working polls come at most 20 hours
#: apart and positions about 8, except from a phone that is off or away.
_STILL_RECORDED = timedelta(days=7)
_ACT = NORA_ACT.c
_CURRENT_BUILD = sa.select(ROLLUP_BUILD.c.id).where(
    ROLLUP_BUILD.c.status == "current",
).scalar_subquery()


class ConditionSources:
    def __init__(self, conn: AsyncConnection, *, lock: bool = True) -> None:
        self._conn = conn
        self._lock = lock  # A read-only snapshot cannot lock the rows it reads.

    async def resolve(self, intention: RowData, condition: ConditionValue) -> set[Source]:
        if isinstance(condition, IdentityEvent):
            return {(condition.platform, "")}
        if isinstance(condition, ItemMatch):
            return await self.items(intention, condition)
        if isinstance(condition, (ActEvent, OwnDelivery)):
            stmt = sa.select(_ACT.executor, _ACT.destination).where(
                _ACT.unit == intention["unit"], _ACT.state == "live", graph_visible(NORA_ACT),
                self.act_match(intention, condition),
            ).order_by(_ACT.asserted_at.desc(), _ACT.id.desc()).limit(1)
            act = (await self._conn.execute(stmt)).mappings().one_or_none()
            if act is not None:
                return self.act_source(act)
            platform, _ = split_room(intention["origin_room"] or "")
            return {(platform, "")} if platform else set()
        aggregate = await self.aggregate(intention["unit"], condition.graph_id)
        return await self.aggregate_sources(*aggregate) if aggregate is not None else set()

    @staticmethod
    def act_match(intention: RowData, condition: ActEvent | OwnDelivery) -> sa.ColumnElement[bool]:
        if isinstance(condition, OwnDelivery):
            return sa.and_(
                _ACT.act_kind == "delivery", _ACT.fulfils.is_(True),
                _ACT.authority_intention == intention["id"],
            )
        return sa.and_(
            _ACT.id == condition.act_id,
            sa.or_(_ACT.authority_intention.is_(None), _ACT.authority_intention == intention["id"]),
        )

    @staticmethod
    def act_source(act: RowData) -> set[Source]:
        platform = executor_health_platform(act["executor"], act["destination"])
        return {(platform, "")} if platform else set()

    async def aggregate(self, unit: str, graph_id: str) -> tuple[sa.Table, RowData] | None:
        for name in AGGREGATE_FAMILIES:
            table = METADATA.tables[name]
            c = table.c
            stmt = sa.select(table).where(
                c.unit == unit, c.graph_id == graph_id, c.state == "live", graph_visible(table),
            )
            if "build_id" in c:
                stmt = stmt.where(c.build_id == _CURRENT_BUILD, ~aggregate_unavailable(table))
            result = await self._conn.execute(
                stmt.with_for_update(read=True) if self._lock else stmt,
            )
            row = result.mappings().one_or_none()
            if row is not None:
                return table, dict(row)
        return None

    async def aggregate_sources(self, table: sa.Table, row: RowData) -> set[Source]:
        if table.name == "platform_object_state":
            return {(row["platform"], "")}
        if table.name.startswith("presence_"):
            circle = row.get("circle_id")
            if circle is None and (place_id := row.get("place_id")) is not None:
                place = PRESENCE_DERIVED_PLACES
                circle = await self._conn.scalar(sa.select(place.c.circle_id).where(
                    place.c.unit == row["unit"], place.c.id == place_id,
                    place.c.state == "live", place.c.build_id == row["build_id"],
                    graph_visible(place), ~aggregate_unavailable(place),
                ))
                return {("presence", circle)} if circle else set()
            if circle:
                return {("presence", circle)}
            subject = row.get("subject_id")
            return await self._presence_sources(row["unit"], subject)
        sources: set[Source] = set()
        entries = Lineage.from_json(row.get("build_lineage")).section(ROW)
        for entry in entries:
            if entry.kind == "message" and entry.origin:
                platform, _ = split_room(entry.origin)
                if not platform:
                    return set()
                sources.add((platform, ""))
            elif entry.kind == "presence" and entry.subject:
                found = await self._presence_sources(row["unit"], entry.subject)
                if not found:
                    return set()
                sources.update(found)
            elif entry.kind == "social" and entry.subject:
                s = SOCIAL_ITEM.c
                networks = set(await self._conn.scalars(sa.select(s.network).where(
                    s.unit == row["unit"], s.person == entry.subject, s.state == "live",
                    graph_visible(SOCIAL_ITEM),
                ).distinct()))
                if not networks:
                    return set()
                sources.update((f"social.{network}", "") for network in networks)
            else:
                return set()
        return sources

    async def items(self, intention: RowData, condition: ItemMatch) -> set[Source]:
        """The health sources an item family's items come from; none known is never healthy."""
        unit = intention["unit"]
        now = sql_clock(self._conn, None) or datetime.now(UTC)
        since = now - _STILL_RECORDED
        if condition.family == "presence":
            return await self._presence_sources(unit, condition.about, since)
        if condition.family == "social":
            p = SOCIAL_POLL.c
            stmt = sa.select(p.network).where(
                p.unit == unit, p.person == condition.about, graph_visible(SOCIAL_POLL),
                p.asserted_at > since, p.asserted_at <= now,
            ).distinct()
            # A trigger on one network depends on that network's poll alone.
            named = {c.value for c in condition.where if c.field == "network" and c.op == "equals"}
            if named:
                stmt = stmt.where(p.network.in_(named))
            return {(f"social.{network}", "") for network in await self._conn.scalars(stmt)}
        e, target = EDGE.c, ENTITY.c
        kinds = await self._conn.scalars(sa.select(target.source_ref_kind).join(
            EDGE, sa.and_(e.dst_id == target.id, e.unit == target.unit),
        ).where(
            e.unit == unit, e.type == "watches", e.state == "live", e.src_id == intention["id"],
            e.dst_id == condition.about, target.state == "admitted",
            target.source_ref_kind.is_not(None), graph_visible(EDGE), graph_visible(ENTITY),
        ).distinct())
        return {(f"watch.{kind}", condition.about) for kind in kinds}

    async def _presence_sources(
        self, unit: str, subject: str | None, since: datetime | None = None,
    ) -> set[Source]:
        if subject is None:
            return set()
        p = PRESENCE_FIXES.c
        circles = await self._conn.scalars(sa.select(p.circle_id).where(
            p.unit == unit, p.person_id == subject, fixes_at_clock(self._conn),
            p.ts > int(since.timestamp() * 1000) if since is not None else sa.true(),
        ).distinct())
        return {("presence", circle) for circle in circles}
