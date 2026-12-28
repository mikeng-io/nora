"""Attach computed graph identity and source scope to Rollup row writes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_registration import InputScope, aggregate_minimum_exposure, stay_identity
from nora.domain.lineage import Lineage, room_ref
from nora.domain.rollup_sources import RollupSources
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import SqlItemRegistration, epoch_ms, item_graph_id
from nora.infra.sql.schema import (
    MESSAGE_REACTION,
    MESSAGES,
    METADATA,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROLLUP_RESPONSE,
    SOCIAL_ITEM,
)

_PRESENCE_INTERVAL = frozenset(
    {
        "presence_stays",
        "presence_trips",
        "presence_derived_places",
        "presence_corridors",
    }
)
#: The tables a build of the statistics computes, each row with its build.
COMPUTED_TABLES = (
    "presence_stays",
    "presence_trips",
    "presence_derived_places",
    "presence_corridors",
    "presence_occupancy",
    "presence_place_rhythm",
    "rollup_colocation",
    "rollup_outing",
    "rollup_daybook",
    "rollup_tie",
    "rollup_response",
)
_GROWING_SPANS = frozenset({"presence_derived_places", "presence_corridors"})
_POSITIONS = {
    "presence_trips": ("subject_id", "circle_id"),
    "presence_derived_places": ("subject_id", "circle_id", "first_seen_ts"),
    "presence_corridors": ("subject_id", "sequence"),
}


_ROLLUP_KEYS = {
    "rollup_colocation": ("persons",),
    "rollup_outing": ("persons",),
    "rollup_daybook": ("person_id", "local_date"),
    "rollup_tie": ("person_a", "person_b", "iso_week"),
}


def rollup_key(table: sa.Table, row: RowData) -> tuple[Any, ...]:
    if table is ROLLUP_RESPONSE:
        return (item_graph_id("messages", (row["message_id"],), row["unit"]),)
    return tuple(row[name] for name in (*_ROLLUP_KEYS[table.name], "valid_from_ms", "valid_to_ms"))


def span_key(table: sa.Table, row: RowData) -> tuple[Any, ...]:
    if table is PRESENCE_STAYS:
        return tuple(stay_identity(row).values())
    return tuple(row[name] for name in _POSITIONS[table.name])


def content_hash(row: RowData) -> str:
    return hashlib.sha256(json.dumps(dict(row), sort_keys=True, default=str).encode()).hexdigest()


def _interval(row: RowData, table: str) -> tuple[datetime, datetime] | None:
    if table.startswith("rollup_"):
        lo, hi = row["valid_from_ms"], row["valid_to_ms"]
    elif table in {"presence_stays", "presence_trips"}:
        lo, hi = row["started_ts"], row["ended_ts"]
    elif table in _PRESENCE_INTERVAL:
        lo, hi = row["first_seen_ts"], row["last_seen_ts"]
    else:
        return None
    start, end = epoch_ms(lo), epoch_ms(hi)
    if start is None or end is None:
        raise ValueError(f"missing aggregate interval for {table}")
    return start, end


def _participants(row: RowData) -> Iterable[str]:
    if identities := row.get("persons"):
        return tuple(identities)
    if "person_a" in row:
        return (row["person_a"], row["person_b"])
    if "responders" in row:
        return (*row["responders"], *row["named_persons"])
    if subject := row.get("subject_id", row.get("person_id")):
        return (subject,)
    return ()


class AggregateWrites:
    """Registration for the existing Postgres Rollup writers."""

    def __init__(self, graph: SqlCognitiveGraph, registration: SqlItemRegistration | None) -> None:
        self.graph = graph
        self.registration = registration

    async def annotate(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        row: RowData,
        *,
        key: tuple[Any, ...],
        unit: str | None,
        inputs: Iterable[RowData | InputScope] = (),
        asserted_at: datetime | None = None,
        live: bool = True,
        register: bool = True,
    ) -> dict[str, Any]:
        interval = _interval(row, table.name)
        identity_interval = interval
        if interval is not None and table.name in _GROWING_SPANS:
            # A growing span keeps the identity of its first observed point.
            identity_interval = (interval[0], interval[0])
        occurred_at = interval[0] if interval else epoch_ms(row["updated_ts"])
        recorded_at = asserted_at or row.get("recorded_at")
        if recorded_at is None:
            recorded_at = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
        build_lineage = Lineage.from_json(row.get("build_lineage"))
        values = await self.graph.aggregate_planes(
            conn,
            table,
            unit=unit,
            key=key,
            interval=interval,
            identity_interval=identity_interval,
            occurred_at=occurred_at,
            asserted_at=recorded_at,
            room=room_ref(row.get("platform"), row.get("conversation_id")),
            identities=_participants(row),
            minimum=aggregate_minimum_exposure(table.name, build_lineage),
            build_lineage=row.get("build_lineage"),
            inputs=inputs,
            revisions=self.registration.revisions() if live and self.registration else None,
            register=register,
        )
        return {"recorded_at": recorded_at, **values} if "recorded_at" in table.c else values

    async def rollup_inputs(
        self, conn: AsyncConnection, *, unit: str, build: int,
    ) -> RollupSources:
        """Read what the unit's rows rest on, once for all of them."""
        stays, places = PRESENCE_STAYS.c, PRESENCE_DERIVED_PLACES.c
        messages, reactions, items = MESSAGES.c, MESSAGE_REACTION.c, SOCIAL_ITEM.c
        found = RollupSources()
        found.add("stay", (tuple(r) for r in await conn.execute(sa.select(
            stays.subject_id, stays.started_ts, stays.ended_ts, stays.exposure,
            sa.cast(stays.lineage, sa.Text),
        ).where(
            stays.unit == unit, stays.state == "live", stays.build_id == build,
            graph_visible(PRESENCE_STAYS, unit=unit),
        ))))
        found.add("home", ((r[0], None, None, r[1], r[2]) for r in await conn.execute(sa.select(
            places.subject_id, places.exposure, sa.cast(places.lineage, sa.Text),
        ).where(
            places.unit == unit, places.state == "live", places.build_id == build,
            places.source_kind == "home", graph_visible(PRESENCE_DERIVED_PLACES, unit=unit),
        ))))
        found.add("message", (((r[0], r[1]), r[2], r[2], r[3], r[4]) for r in await conn.execute(
            sa.select(
                messages.platform, messages.conversation_id, messages.ts, messages.exposure,
                sa.cast(messages.lineage, sa.Text),
            ).where(
                messages.unit == unit, messages.state == "live",
                graph_visible(MESSAGES, unit=unit),
            ))))
        found.add("reaction", ((r[0], r[1], r[1], r[2], r[3]) for r in await conn.execute(
            sa.select(
                reactions.message_id, reactions.ts, reactions.exposure,
                sa.cast(reactions.lineage, sa.Text),
            ).where(
                reactions.unit == unit, reactions.state == "live", reactions.removed == 0,
                graph_visible(MESSAGE_REACTION, unit=unit),
            ))))
        found.add("social", ((r[0], r[1], r[1], r[2], r[3]) for r in await conn.execute(sa.select(
            # Milliseconds like the others, and exact: a day's end is its last whole one.
            items.person, sa.extract("epoch", items.taken_at) * 1000, items.exposure,
            sa.cast(items.lineage, sa.Text),
        ).where(
            items.unit == unit, items.state == "live", graph_visible(SOCIAL_ITEM, unit=unit),
        ))))
        return found

    async def retire(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        rows: Iterable[RowData],
    ) -> None:
        for row in rows:
            if row["graph_id"] is not None:
                await self.graph.tombstone_in(
                    conn,
                    table,
                    row_id=row["graph_id"],
                    unit=row["unit"],
                    content_hash=content_hash(row),
                )

    async def presence_planes(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        row: RowData,
        *,
        unit: str | None,
        existing: RowData | None = None,
    ) -> dict[str, Any]:
        from nora.infra.sql.schema import PRESENCE_FIXES, PRESENCE_TRIPS

        family = table.name

        def unit_filter(relation: sa.Table) -> Any:
            return relation.c.unit.is_not_distinct_from(unit)

        subject = row["subject_id"]
        if family in {"presence_stays", "presence_trips"}:
            source = PRESENCE_FIXES
            source_query = sa.select(source).where(
                unit_filter(source),
                source.c.person_id == row["person_id"],
                source.c.circle_id == row["circle_id"],
                source.c.ts.between(row["started_ts"], row["ended_ts"]),
            )
            semantic_key = (*span_key(table, row), unit)
        elif family == "presence_corridors":
            source = PRESENCE_TRIPS
            source_query = sa.select(source).where(
                unit_filter(source),
                source.c.subject_id == subject,
                source.c.build_id == row["build_id"],
                source.c.state == "live",
                source.c.started_ts.between(row["first_seen_ts"], row["last_seen_ts"]),
            )
            # The first trip identifies the corridor; the representative can change.
            semantic_key = (subject, row["first_seen_ts"], unit)
        elif family == "presence_derived_places":
            source = PRESENCE_STAYS
            source_query = sa.select(source).where(
                unit_filter(source),
                source.c.subject_id == subject,
                source.c.build_id == row["build_id"],
                source.c.state == "live",
                source.c.circle_id == row["circle_id"],
                source.c.started_ts.between(row["first_seen_ts"], row["last_seen_ts"]),
            )
            semantic_key = (*span_key(table, row), unit)
        else:
            source = PRESENCE_STAYS
            source_query = sa.select(source).where(
                unit_filter(source),
                source.c.subject_id == subject,
                source.c.build_id == row["build_id"],
                source.c.place_id == row["place_id"],
                source.c.state == "live",
            )
            place = (
                await conn.execute(
                    sa.select(
                        PRESENCE_DERIVED_PLACES.c.graph_id,
                        PRESENCE_DERIVED_PLACES.c.circle_id,
                        PRESENCE_DERIVED_PLACES.c.first_seen_ts,
                    ).where(
                        PRESENCE_DERIVED_PLACES.c.id == row["place_id"],
                        graph_visible(PRESENCE_DERIVED_PLACES, unit=unit),
                    )
                )
            ).first()
            if place is None:
                raise ValueError("a presence bucket has no registered place")
            semantic_key = (
                subject,
                place.graph_id or (place.circle_id, place.first_seen_ts),
                unit,
                row.get("hour_of_week"),
            )
        inputs: Iterable[RowData | InputScope] = (
            await conn.execute(source_query.where(graph_visible(source, unit=unit)))
        ).mappings().all()
        if source is PRESENCE_FIXES:
            inputs = [
                InputScope("location", Lineage())
                for _ in inputs
            ]
        return await self.annotate(
            conn,
            table,
            row,
            key=semantic_key,
            unit=unit,
            inputs=inputs,
            asserted_at=existing["recorded_at"] if existing else None,
        )

    async def store_presence(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        values: RowData,
        *,
        old: RowData | None = None,
    ) -> int | None:
        reg = self.registration
        units = await reg.scope.person_units(values["subject_id"]) if reg else ()
        picked = None
        for unit in units or (None,):
            if table is PRESENCE_STAYS:
                stay_id = await conn.scalar(sa.select(table.c.id).filter_by(
                    **stay_identity(values), build_id=values["build_id"], unit=unit, state="live",
                ).order_by(table.c.id).limit(1))
                if stay_id is not None:
                    picked = picked or stay_id
                    continue
            existing = old if old is not None and old["unit"] == unit else None
            if old is not None and existing is None:
                columns = _POSITIONS[table.name]
                match = [table.c[name] == old[name] for name in columns]
                existing = (
                    (
                        await conn.execute(
                            sa.select(table).where(
                                *match,
                                table.c.build_id == old["build_id"],
                                table.c.unit.is_not_distinct_from(unit),
                                table.c.state == "live",
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
            if reg is None:
                data = dict(values)
            else:
                data = {
                    **values,
                    **await self.presence_planes(
                        conn,
                        table,
                        values,
                        unit=unit,
                        existing=existing,
                    ),
                }
            if existing is None:
                stmt = sa.insert(table).values(**data)
                if "id" in table.c and picked is None:
                    picked = await conn.scalar(stmt.returning(table.c.id))
                else:
                    await conn.execute(stmt)
            else:
                await conn.execute(
                    sa.update(table)
                    .where(
                        table.c.id == existing["id"],
                    )
                    .values(**data)
                )
                prior_id = existing["graph_id"]
                if prior_id is not None and prior_id != data.get("graph_id"):
                    live_copy = await conn.scalar(sa.select(sa.exists().where(
                        table.c.graph_id == prior_id, table.c.unit == unit, table.c.state == "live",
                    )))
                    if not live_copy:
                        await self.retire(conn, table, (existing,))
                if picked is None:
                    picked = existing.get("id")
        return picked

    async def of_today(self, table: sa.Table, subject: str) -> sa.ColumnElement[bool]:
        """The subject's rows a write may change: those of the units they are in now, and those
        of no unit. A copy elsewhere stays as it was."""
        reg = self.registration
        return sa.true() if reg is None else sa.or_(
            table.c.unit.is_(None), table.c.unit.in_(await reg.scope.person_units(subject)))

    async def _rows_of_today(self, rows: Sequence[RowData]) -> list[RowData]:
        """`of_today` of rows that are read already."""
        reg = self.registration
        if reg is None:
            return list(rows)
        units = {subject: await reg.scope.person_units(subject)
                 for subject in {row["subject_id"] for row in rows}}
        return [row for row in rows
                if row["unit"] is None or row["unit"] in units[row["subject_id"]]]

    async def span_copies(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        row_id: int,
    ) -> list[RowData]:
        """The row in each unit its subject is in now."""
        first = (
            (await conn.execute(sa.select(table).where(table.c.id == row_id))).mappings().first()
        )
        if first is None:
            return []
        columns = _POSITIONS[table.name]
        return await self._rows_of_today(
            (
                await conn.execute(
                    sa.select(table).where(
                        *(table.c[c] == first[c] for c in columns),
                        table.c.build_id == first["build_id"],
                        table.c.state == "live",
                    )
                )
            )
            .mappings()
            .all()
        )

    async def discard_rows(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        *where: Any,
    ) -> None:
        rows = (
            (
                await conn.execute(
                    sa.select(table).where(*where, table.c.state == "live").with_for_update()
                )
            )
            .mappings()
            .all()
        )
        await self.retire(conn, table, await self._rows_of_today(rows))
        await conn.execute(sa.delete(table).where(*where, table.c.graph_id.is_(None)))

    def _is_off(self, unit: str) -> bool:
        return self.registration is not None and unit not in self.registration.scope.units_on()

    async def carry_over(self, conn: AsyncConnection, previous: int, new: int) -> None:
        """Move what the units that are off have in the build `previous` to `new`, where they
        find it when they are put back."""
        if self.registration is None:
            return
        on = self.registration.scope.units_on()
        for name in COMPUTED_TABLES:
            table = METADATA.tables[name]
            await conn.execute(sa.update(table).where(
                table.c.build_id == previous, table.c.state == "live",
                table.c.unit.not_in(on),
            ).values(build_id=new))

    async def retire_missing_build(
        self,
        conn: AsyncConnection,
        new: int,
    ) -> None:
        """Retire what the build `new` no longer has, from whichever older build it is live, but not
        what a unit that is off has, for which nothing was computed. What a build begun later has
        stays for its own switch to judge; an earlier one still being computed may be dead."""
        building = set((await conn.execute(sa.select(ROLLUP_BUILD.c.id).where(
            ROLLUP_BUILD.c.status == "building", ROLLUP_BUILD.c.id > new))).scalars())
        for name in COMPUTED_TABLES:
            table = METADATA.tables[name]
            newer = table.alias("newer")
            produced = sa.exists().where(
                newer.c.build_id == new,
                newer.c.state == "live",
                newer.c.unit == table.c.unit,
                newer.c.graph_id == table.c.graph_id,
            )
            rows = (
                (
                    await conn.execute(
                        sa.select(table).where(
                            table.c.build_id != new,
                            table.c.state == "live",
                            table.c.graph_id.is_not(None),
                            ~produced,
                        )
                    )
                )
                .mappings()
                .all()
            )
            # Retiring a row retires its copy in every build, so once is enough: by the newest.
            held = {(row["unit"], row["graph_id"]) for row in rows
                    if row["build_id"] in building or self._is_off(row["unit"])}
            left = {key: row for row in sorted(rows, key=lambda row: row["build_id"])
                    if (key := (row["unit"], row["graph_id"])) not in held}
            await self.retire(conn, table, left.values())
