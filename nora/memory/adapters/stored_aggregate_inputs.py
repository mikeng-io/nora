"""Fetch retained aggregate provenance one relationship at a time for a page."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import FromClause

from nora.domain.lineage import ROW, Lineage, split_room
from nora.infra.sql.cognitive_graph_store import RowData
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import (
    MESSAGE_REACTION,
    MESSAGES,
    PLATFORM_OBSERVATION,
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    SOCIAL_ITEM,
)

PlacedRows = Sequence[tuple[RowData, str, bool]]


def records(values: Sequence[dict[str, Any]], **types: sa.types.TypeEngine) -> FromClause:
    return sa.func.jsonb_to_recordset(sa.literal(values, type_=JSONB)).table_valued(
        *(sa.column(name, type_) for name, type_ in types.items()),
    ).render_derived(with_types=True)


class AggregateInputs:
    """Page-local provenance. Only the three inherited planes leave the queries."""

    def __init__(self) -> None:
        self.inputs: dict[int, list[RowData]] = defaultdict(list)
        self.places: dict[int, RowData] = {}
        self.links: dict[str, dict[int, int]] = {}

    def links_for(self, slot: int) -> dict[str, int]:
        return {key: ids[slot] for key, ids in self.links.items() if slot in ids}

    async def _load(
        self, conn: AsyncConnection, table: sa.Table, requests: FromClause,
        *predicates: sa.ColumnElement[bool],
    ) -> None:
        c, r = table.c, requests.c
        rows = await conn.execute(sa.select(
            r.slot, c.exposure, c.excluded_identities, c.lineage,
        ).select_from(requests.join(table, sa.and_(
            c.unit == r.unit, c.state == "live", graph_visible(table, unit=r.unit), *predicates,
        ))))
        for row in rows.mappings():
            self.inputs[row["slot"]].append(row)

    async def rollups(self, conn: AsyncConnection, name: str, rows: PlacedRows) -> None:
        presence, rooms, social, responses, reactions = [], [], [], [], []
        for slot, (row, unit, _) in enumerate(rows):
            key = {"slot": slot, "unit": unit, "build": row["build_id"],
                       "low": row["valid_from_ms"], "high": row["valid_to_ms"]}
            entries = Lineage.from_json(row["build_lineage"]).section(ROW)
            subjects = {entry.subject for entry in entries if entry.kind == "presence"}
            presence.extend({**key, "person": person} for person in subjects)
            room_keys = {split_room(e.origin) for e in entries if e.kind == "message" and e.origin}
            rooms.extend({**key, "platform": p, "room": r} for p, r in room_keys)
            if name == "rollup_response":
                msg = {**key, "id": row["message_id"]}
                if not room_keys:
                    responses.append(msg)
                if row["reactions"]:
                    reactions.append(msg)
            people = {e.subject for e in entries if e.kind == "social"}
            social.extend({**key, "person": person} for person in people)
        types = {"slot": sa.Integer(), "unit": sa.Text(),
                 "low": sa.BigInteger(), "high": sa.BigInteger()}
        if presence:
            r = records(presence, **types, person=sa.Text(), build=sa.BigInteger())
            c = PRESENCE_STAYS.c
            await self._load(
                conn, PRESENCE_STAYS, r, c.subject_id == r.c.person, c.build_id == r.c.build,
                c.started_ts <= r.c.high, c.ended_ts >= r.c.low,
            )
            c = PRESENCE_DERIVED_PLACES.c
            await self._load(
                conn, PRESENCE_DERIVED_PLACES, r, c.subject_id == r.c.person,
                c.build_id == r.c.build, c.source_kind == "home",
            )
        if rooms:
            r = records(rooms, **types, platform=sa.Text(), room=sa.Text())
            c = MESSAGES.c
            await self._load(
                conn, MESSAGES, r, c.platform == r.c.platform, c.conversation_id == r.c.room,
                c.ts.between(r.c.low, r.c.high),
            )
        if responses:
            r = records(responses, **types, id=sa.Integer())
            c = MESSAGES.c
            # The exact response target uses the old route regardless of its row state.
            found = await conn.execute(sa.select(
                r.c.slot, c.exposure, c.excluded_identities, c.lineage,
            ).select_from(r.join(
                MESSAGES, (c.id == r.c.id) & graph_visible(MESSAGES, unit=r.c.unit),
            )))
            for item in found.mappings():
                self.inputs[item["slot"]].append(item)
        if reactions:
            r = records(reactions, **types, id=sa.Integer())
            c = MESSAGE_REACTION.c
            await self._load(
                conn, MESSAGE_REACTION, r, c.removed == 0, c.message_id == r.c.id,
                c.ts.between(r.c.low, r.c.high),
            )
        if social:
            r = records(social, **types, person=sa.Text())
            c = SOCIAL_ITEM.c
            await self._load(
                conn, SOCIAL_ITEM, r, c.person == r.c.person,
                c.taken_at.between(sa.func.to_timestamp(r.c.low / 1000.0),
                                   sa.func.to_timestamp(r.c.high / 1000.0)),
            )

    async def spans(self, conn: AsyncConnection, name: str, rows: PlacedRows) -> None:
        if name in {"presence_stays", "presence_trips", "presence_places"}:
            return
        types = {"slot": sa.Integer(), "unit": sa.Text(),
                 "subject": sa.Text(), "build": sa.BigInteger()}
        data = [{"slot": i, "unit": unit, "subject": row["subject_id"], "build": row["build_id"],
                     "circle": row.get("circle_id"), "low": row.get("first_seen_ts"),
                     "high": row.get("last_seen_ts"), "place": row.get("place_id")}
                for i, (row, unit, _) in enumerate(rows)]
        if name == "presence_corridors":
            r = records(data, **types, low=sa.BigInteger(), high=sa.BigInteger())
            c = PRESENCE_TRIPS.c
            await self._load(
                conn, PRESENCE_TRIPS, r, c.subject_id == r.c.subject, c.build_id == r.c.build,
                c.started_ts.between(r.c.low, r.c.high),
            )
        elif name == "presence_derived_places":
            r = records(data, **types, low=sa.BigInteger(), high=sa.BigInteger(), circle=sa.Text())
            c = PRESENCE_STAYS.c
            await self._load(
                conn, PRESENCE_STAYS, r, c.subject_id == r.c.subject, c.build_id == r.c.build,
                c.circle_id == r.c.circle, c.started_ts.between(r.c.low, r.c.high),
            )
        else:
            r = records(data, **types, place=sa.Integer())
            c = PRESENCE_STAYS.c
            await self._load(
                conn, PRESENCE_STAYS, r, c.subject_id == r.c.subject, c.build_id == r.c.build,
                c.place_id == r.c.place,
            )
            p = PRESENCE_DERIVED_PLACES.c
            found = await conn.execute(sa.select(
                r.c.slot, p.graph_id, p.circle_id, p.first_seen_ts,
            ).select_from(r.join(PRESENCE_DERIVED_PLACES, sa.and_(
                p.id == r.c.place, graph_visible(PRESENCE_DERIVED_PLACES, unit=r.c.unit),
            ))))
            self.places.update((row["slot"], row) for row in found.mappings())

    async def span_links(self, conn: AsyncConnection, rows: PlacedRows) -> None:
        for key, table, positions in (
            ("place_id", PRESENCE_DERIVED_PLACES, ("subject_id", "circle_id", "first_seen_ts")),
            ("corridor_id", PRESENCE_CORRIDORS, ("subject_id", "sequence")),
        ):
            data = [{"slot": slot, "unit": unit, "id": row[key]}
                    for slot, (row, unit, _) in enumerate(rows) if row.get(key) is not None]
            if not data:
                continue
            requests = records(data, slot=sa.Integer(), unit=sa.Text(), id=sa.Integer())
            r = requests.c
            source, copy = table.alias("span_source"), table.alias("span_copy")
            linked = requests.join(source, source.c.id == r.id).join(copy, sa.and_(
                copy.c.unit == r.unit, copy.c.build_id == source.c.build_id, copy.c.state == "live",
                *(copy.c[name] == source.c[name] for name in positions),
            ))
            found = await conn.execute(
                sa.select(r.slot, copy.c.id).select_from(linked)
                .ext(distinct_on(r.slot)).order_by(r.slot, copy.c.id),
            )
            self.links[key] = dict(found.all())

    async def heads(self, conn: AsyncConnection, rows: PlacedRows) -> None:
        c = PLATFORM_OBSERVATION.c
        fields = (
            "platform", "account_key", "conversation_id", "thread", "source_kind", "object_ref",
        )
        r = records([
            dict(slot=slot, unit=unit, high=row["head_observation_id"] or 0,
                 **{name: row[name] for name in fields})
            for slot, (row, unit, _) in enumerate(rows)
        ], slot=sa.Integer(), unit=sa.Text(), high=sa.BigInteger(),
            **{name: sa.Text() for name in fields})
        # Head registration inherits restrictions from every retained observation.
        rows = await conn.execute(sa.select(
            r.c.slot, c.exposure, c.excluded_identities, c.lineage, c.identities,
        ).select_from(r.join(PLATFORM_OBSERVATION, sa.and_(
            c.unit == r.c.unit, c.state == "live", c.id <= r.c.high,
            *(c[name] == r.c[name] for name in fields),
        ))))
        for item in rows.mappings():
            self.inputs[item["slot"]].append(item)
