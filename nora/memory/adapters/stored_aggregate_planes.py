"""Place retained aggregates from persisted values and batched provenance."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.aggregate_writes import AggregateWrites, rollup_key
from nora.infra.sql.cognitive_graph_store import RowData
from nora.infra.sql.item_registration import RegistrationScope, epoch_ms
from nora.memory.adapters.stored_aggregate_inputs import AggregateInputs, PlacedRows


class AggregatePlanes:
    def __init__(self, writes: AggregateWrites, scope: RegistrationScope) -> None:
        self.writes = writes
        self.scope = scope
        self._circle_placements: dict[str, dict[str | None, tuple[str, ...]]] = {}
        self._person_units: dict[str, tuple[str, ...]] = {}

    async def units_for(self, table: sa.Table, row: RowData) -> tuple[str, ...]:
        if table.name.startswith("rollup_"):
            return (row["unit"],)
        if table.name == "platform_object_state":
            unit = self.scope.room_unit(row["platform"], row["conversation_id"])
            return (unit,) if unit else ()
        if table.name == "presence_places":
            return tuple(unit for unit in await self._places(row["circle_id"]) if unit is not None)
        person = row["subject_id"]
        if person not in self._person_units:
            self._person_units[person] = await self.scope.person_units(person)
        return self._person_units[person]

    async def _places(self, circle: str) -> dict[str | None, tuple[str, ...]]:
        if circle not in self._circle_placements:
            self._circle_placements[circle] = await self.scope.circle_placements(circle) or {}
        return self._circle_placements[circle]

    async def prepare(
        self, conn: AsyncConnection, table: sa.Table, rows: PlacedRows,
    ) -> AggregateInputs:
        batch = AggregateInputs()
        if table.name.startswith("rollup_"):
            await batch.rollups(conn, table.name, rows)
        elif table.name == "platform_object_state":
            await batch.heads(conn, rows)
        elif table.name != "presence_places":
            await batch.span_links(conn, rows)
            await batch.spans(conn, table.name, [
                ({**row, **batch.links_for(slot)}, unit, first)
                for slot, (row, unit, first) in enumerate(rows)
            ])
        return batch

    async def values(
        self, conn: AsyncConnection, table: sa.Table, row: RowData, unit: str, *,
        batch: AggregateInputs, slot: int,
    ) -> dict[str, Any]:
        family = table.name
        inputs = batch.inputs.get(slot, ())
        if family == "platform_object_state":
            key = tuple(row[name] for name in (
                "platform", "account_key", "conversation_id", "thread", "source_kind", "object_ref",
            ))
            return await self.writes.graph.aggregate_planes(
                conn, table, unit=unit, key=(*key, unit), occurred_at=epoch_ms(row["observed_ms"]),
                asserted_at=row["updated_at"], room=row["conversation_id"], inputs=inputs,
                identities={person for source in inputs for person in source["identities"]},
                register=False,
            )
        if family == "presence_places":
            at = epoch_ms(row["updated_ms"])
            if at is None:
                raise ValueError("missing saved-place timestamp")
            return await self.writes.graph.aggregate_planes(
                conn, table, unit=unit, key=(row["circle_id"], row["place_id"], unit),
                occurred_at=at, asserted_at=at, minimum="internal",
                identities=(await self._places(row["circle_id"]))[unit], register=False,
            )
        if family.startswith("rollup_"):
            return await self.writes.annotate(
                conn, table, row, unit=unit, key=rollup_key(table, row), inputs=inputs,
                live=False, register=False,
            )
        links = batch.links_for(slot)
        subject = row["subject_id"]
        if family == "presence_corridors":
            key = (subject, row["first_seen_ts"], unit)
        elif family == "presence_derived_places":
            key = (subject, row["circle_id"], row["first_seen_ts"], unit)
        elif family in {"presence_stays", "presence_trips"}:
            # Raw fixes contributed only the minimum internal exposure.
            key = (subject, row["circle_id"], unit)
        else:
            if (place := batch.places.get(slot)) is None:
                raise ValueError("a presence bucket has no registered place")
            key = (subject, place["graph_id"] or (place["circle_id"], place["first_seen_ts"]),
                   unit, row.get("hour_of_week"))
        return {
            **links,
            **await self.writes.annotate(
                conn, table, {**row, **links}, unit=unit, key=key, inputs=inputs,
                live=False, register=False,
            ),
        }
