"""Resolve retained Rollup rows and current heads in their source units."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.aggregate_writes import AggregateWrites, rollup_key
from nora.infra.sql.cognitive_graph_store import RowData
from nora.infra.sql.item_registration import RegistrationScope, epoch_ms
from nora.infra.sql.schema import (
    PLATFORM_OBSERVATION,
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
)


class AggregatePlanes:
    def __init__(self, writes: AggregateWrites, scope: RegistrationScope) -> None:
        self.writes = writes
        self.scope = scope
        self._circle_placements: dict[str, dict[str | None, tuple[str, ...]]] = {}

    async def units_for(self, table: sa.Table, row: RowData) -> tuple[str, ...]:
        if table.name.startswith("rollup_"):
            return (row["unit"],)
        if table.name == "platform_object_state":
            unit = self.scope.room_unit(row["platform"], row["conversation_id"])
            return (unit,) if unit else ()
        if table.name == "presence_places":
            return tuple(unit for unit in await self._places(row["circle_id"]) if unit is not None)
        return await self.scope.person_units(row["subject_id"])

    async def _places(self, circle: str) -> dict[str | None, tuple[str, ...]]:
        if circle not in self._circle_placements:
            self._circle_placements[circle] = await self.scope.circle_placements(circle) or {}
        return self._circle_placements[circle]

    async def _link(
        self, conn: AsyncConnection, source: sa.Table, id_: int, unit: str,
    ) -> int:
        candidates = await self.writes.span_copies(conn, source, id_)
        return next((row["id"] for row in candidates if row["unit"] == unit), id_)

    async def values(
        self, conn: AsyncConnection, table: sa.Table, row: RowData, unit: str,
    ) -> dict[str, Any]:
        family = table.name
        if family == "platform_object_state":
            return await self._platform_head(conn, table, row, unit)
        if family == "presence_places":
            at = epoch_ms(row["updated_ms"])
            if at is None:
                raise ValueError("missing saved-place timestamp")
            return await self.writes.graph.aggregate_planes(
                conn, table, unit=unit, key=(row["circle_id"], row["place_id"], unit),
                occurred_at=at, asserted_at=at, minimum="internal",
                identities=(await self._places(row["circle_id"]))[unit],
            )
        if family.startswith("rollup_"):
            inputs = await self.writes.rollup_inputs(conn, table, row, row["build_id"])
            return await self.writes.annotate(
                conn, table, row, unit=unit, key=rollup_key(table, row), inputs=inputs, live=False,
            )
        copies = {}
        if row.get("place_id") is not None:
            copies["place_id"] = await self._link(
                conn, PRESENCE_DERIVED_PLACES, row["place_id"], unit,
            )
        if row.get("corridor_id") is not None:
            copies["corridor_id"] = await self._link(
                conn, PRESENCE_CORRIDORS, row["corridor_id"], unit,
            )
        return {
            **copies,
            **await self.writes.presence_planes(conn, table, {**row, **copies}, unit=unit),
        }

    async def _platform_head(
        self, conn: AsyncConnection, table: sa.Table, row: RowData, unit: str,
    ) -> dict[str, Any]:
        obs = PLATFORM_OBSERVATION
        columns = (obs.c.platform, obs.c.account_key, obs.c.conversation_id,
                   obs.c.thread, obs.c.source_kind, obs.c.object_ref)
        key = tuple(row[column.name] for column in columns)
        inputs = (await conn.execute(
            sa.select(
                obs.c.identities, obs.c.excluded_identities, obs.c.exposure, obs.c.lineage,
            ).where(
                sa.tuple_(*columns) == key,
                obs.c.unit == unit, obs.c.state == "live",
                obs.c.id <= (row["head_observation_id"] or 0),
            )
        )).mappings().all()
        return await self.writes.graph.aggregate_planes(
            conn, table, unit=unit, key=(*key, unit), occurred_at=epoch_ms(row["observed_ms"]),
            asserted_at=row["updated_at"], room=row["conversation_id"], inputs=inputs,
            identities={person for source in inputs for person in source["identities"]},
        )
