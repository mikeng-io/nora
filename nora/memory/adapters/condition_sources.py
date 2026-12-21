"""Resolve typed conditions to the health sources and recorded items that can witness them."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import ROW, Lineage, split_room
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_STIMULUS,
    NORA_ACT,
    PRESENCE_EVENT,
    WATCH_RESULT,
)
from nora.infra.sql.cognitive_graph_store import RowData
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.presence import fixes_at_clock
from nora.infra.sql.schema import (
    METADATA,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    SOCIAL_ITEM,
    SOCIAL_POLL,
)
from nora.infra.sql.social_item_writes import social_item_hidden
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
_ACT = NORA_ACT.c
_CURRENT_BUILD = sa.select(ROLLUP_BUILD.c.id).where(
    ROLLUP_BUILD.c.status == "current",
).scalar_subquery()


class ConditionSources:
    def __init__(self, conn: AsyncConnection) -> None:
        self._conn = conn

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
            result = await self._conn.execute(stmt.with_for_update(read=True))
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
        if condition.family == "presence":
            e = PRESENCE_EVENT.c
            circles = await self._conn.scalars(sa.select(e.circle_id).where(
                e.unit == unit, e.subject_id == condition.about, graph_visible(PRESENCE_EVENT),
            ).distinct())
            return {("presence", circle) for circle in circles}
        if condition.family == "social":
            p = SOCIAL_POLL.c
            networks = await self._conn.scalars(sa.select(p.network).where(
                p.unit == unit, p.person == condition.about, graph_visible(SOCIAL_POLL),
            ).distinct())
            return {(f"social.{network}", "") for network in networks}
        e, target = EDGE.c, ENTITY.c
        kinds = await self._conn.scalars(sa.select(target.source_ref_kind).join(
            EDGE, sa.and_(e.dst_id == target.id, e.unit == target.unit),
        ).where(
            e.unit == unit, e.type == "watches", e.state == "live", e.src_id == intention["id"],
            e.dst_id == condition.about, target.state == "admitted",
            target.source_ref_kind.is_not(None), graph_visible(EDGE), graph_visible(ENTITY),
        ).distinct())
        return {(f"watch.{kind}", condition.about) for kind in kinds}

    async def _presence_sources(self, unit: str, subject: str | None) -> set[Source]:
        if subject is None:
            return set()
        p = PRESENCE_FIXES.c
        circles = await self._conn.scalars(sa.select(p.circle_id).where(
            p.unit == unit, p.person_id == subject, fixes_at_clock(self._conn),
        ).distinct())
        return {("presence", circle) for circle in circles}


@dataclass(frozen=True, slots=True)
class ItemFamily:
    """How one event-match family reads its items: the table, and per row its fields and proof."""

    table: sa.Table
    #: The select of candidate items: each row carries `event_kind`, `fields` and `proved`.
    select: Callable[[str, ItemMatch, str], sa.Select[Any]]
    #: Whose identities the family's retention is kept by: the subject, or any for a watch.
    by_subject: bool = True
    #: Items the source has withdrawn by the clock (None: now), which never match.
    withdrawn: Callable[[datetime | None], sa.ColumnElement[bool]] | None = None


def _planes(table: sa.Table) -> tuple[sa.ColumnElement[Any], ...]:
    c = table.c
    return (c.graph_id, c.unit, c.origin_room, c.lineage, c.exposure, c.identities,
            c.asserted_at, c.occurred_at, c.state)


def _presence(unit: str, condition: ItemMatch, intention: str) -> sa.Select[Any]:
    """A presence event, with the derived place of the stay it bounds as `place`."""
    e, s, p = PRESENCE_EVENT.c, PRESENCE_STAYS.c, PRESENCE_DERIVED_PLACES.c
    stay = sa.and_(
        s.unit == e.unit, s.subject_id == e.subject_id, s.started_ts == e.episode_ts,
        e.event.in_(("stay_began", "stay_ended")), s.build_id == _CURRENT_BUILD,
        s.state == "live", graph_visible(PRESENCE_STAYS), ~aggregate_unavailable(PRESENCE_STAYS),
    )
    place = sa.and_(
        p.unit == s.unit, p.id == s.place_id, p.build_id == s.build_id, p.state == "live",
        graph_visible(PRESENCE_DERIVED_PLACES), ~aggregate_unavailable(PRESENCE_DERIVED_PLACES),
    )
    return sa.select(
        *_planes(PRESENCE_EVENT), e.id, e.event.label("event_kind"),
        sa.func.jsonb_strip_nulls(sa.func.jsonb_build_object("place", p.graph_id)).label("fields"),
        e.source_healthy.label("proved"),
    ).select_from(
        PRESENCE_EVENT.outerjoin(PRESENCE_STAYS, stay).outerjoin(PRESENCE_DERIVED_PLACES, place),
    ).where(e.unit == unit, e.subject_id == condition.about, e.event == condition.kind,
            graph_visible(PRESENCE_EVENT))


def _social(unit: str, condition: ItemMatch, intention: str) -> sa.Select[Any]:
    c = SOCIAL_ITEM.c
    return sa.select(
        *_planes(SOCIAL_ITEM), c.id, c.source_kind.label("event_kind"),
        sa.func.jsonb_strip_nulls(sa.func.jsonb_build_object(
            "network", c.network, "account", c.account,
        )).label("fields"),
        sa.true().label("proved"),
    ).where(c.unit == unit, c.person == condition.about, c.source_kind == condition.kind,
            graph_visible(SOCIAL_ITEM))


def _watch(unit: str, condition: ItemMatch, intention: str) -> sa.Select[Any]:
    """The results of this intention's own live watches on the admitted watched entity: each one
    a change."""
    c, e, target = WATCH_RESULT.c, EDGE.c, ENTITY.c
    return sa.select(
        *_planes(WATCH_RESULT), c.id, sa.literal("changed").label("event_kind"),
        sa.cast(sa.null(), JSONB).label("fields"), sa.true().label("proved"),
    ).join(EDGE, sa.and_(e.id == c.watch_edge, e.unit == c.unit)).join(
        ENTITY, sa.and_(target.id == e.dst_id, target.unit == e.unit),
    ).where(
        c.unit == unit, e.type == "watches", e.state == "live", e.src_id == intention,
        e.dst_id == condition.about, target.state == "admitted",
        graph_visible(WATCH_RESULT), graph_visible(EDGE), graph_visible(ENTITY),
    )


#: One reader per family of `MATCH_FAMILIES`: a new family is one entry here and one there.
ITEM_FAMILIES: Mapping[str, ItemFamily] = {
    "presence": ItemFamily(PRESENCE_EVENT, _presence),
    "social": ItemFamily(SOCIAL_ITEM, _social, withdrawn=lambda now: social_item_hidden(
        SOCIAL_ITEM.c.network, SOCIAL_ITEM.c.item_id, at=now,
    )),
    "watch": ItemFamily(WATCH_RESULT, _watch, by_subject=False),
}


def item_candidates(
    intention: RowData, condition: ItemMatch, now: datetime | None,
) -> sa.Select[Any]:
    """The family's visible items recorded after the intention opened and by the clock, that are
    not already one of its due occurrences, oldest first."""
    family = ITEM_FAMILIES[condition.family]
    c, stimulus = family.table.c, GRAPH_STIMULUS.c
    unit = intention["unit"]
    # Each reader guards its own tables; the composed statement repeats the item's guard so it
    # stands as visible wherever it is executed.
    stmt = family.select(unit, condition, intention["id"]).where(
        c.graph_id.is_not(None), c.state == "live", graph_visible(family.table),
        c.asserted_at > intention["asserted_at"],
        ~sa.exists().where(
            stimulus.unit == unit, stimulus.graph_id == intention["id"],
            stimulus.kind == "intention_due", stimulus.occurrence == c.graph_id,
        ),
    )
    if family.withdrawn is not None:
        stmt = stmt.where(~family.withdrawn(now))
    if now is not None:
        happened = sa.func.coalesce(c.occurred_at, c.asserted_at)
        stmt = stmt.where(c.asserted_at <= now, happened <= now)
    return stmt.order_by(c.asserted_at, c.id)
