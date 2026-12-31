"""The Cognitive Graph's one Postgres store (design/cognition/storage.md):
create a registry row and its kind row, append a revision against a base, and
tombstone — each in a single transaction, so no half-write exists."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql import FromClause

from nora.domain.graph_registration import (
    Exposure,
    InputScope,
    StaleBaseError,
    aggregate_graph_id,
    identities_column,
    inherited_scope,
    source_lineage,
)
from nora.domain.lineage import Lineage, room_key, split_room
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    FORGET_REQUEST,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.room_holds import room_held

RowData = Mapping[str, Any] | sa.RowMapping


@dataclass(frozen=True, slots=True)
class AdmissionTopic:
    row: Mapping[str, Any]
    edges: Sequence[Mapping[str, Any]]
    base_state: str | None


# identity_pointer_in, _admission_base and _merge support writes and use raw identities.
GRAPH_READERS = (
    "nora.memory.adapters.claim_support",
    "nora.memory.adapters.intention_verdicts",
    "nora.memory.adapters.lesson_tally",
    "nora.memory.adapters.lessons",
    "nora.memory.adapters.learning_reads",
)


#: The content a tombstone clears per kind; identity, basis, scope,
#: provenance, times and lifecycle stay.
_CONTENT: dict[sa.Table, tuple[str, ...]] = {
    ENTITY: (
        "name", "aliases", "pointer_kind", "pointer_ref", "source_ref_kind", "source_ref_value",
    ),
    CLAIM: (
        "content", "prediction", "window_end", "grade", "title", "summary", "sort",
        "attribute", "value", "part_of_day", "places", "due", "owed_by", "owed_to",
        "repeats",
    ),
    INTENTION: (
        "content",
        "done_when_form",
        "done_when",
        "holds_while_form",
        "holds_while",
        "drop_when_form",
        "drop_when",
        "trigger",
        "event",
    ),
    EDGE: (),
}

_IN_PLACE_CONTENT: dict[str, tuple[str, ...]] = {
    "presence_places": ("name", "lat", "lng", "radius_m", "address"),
    "platform_object_state": ("source_state", "source_position", "coverage", "head_observation_id"),
    "messages": ("body", "raw_json", "media_json", "external_files_json"),
    "media_item": ("sha256", "media_type", "filename", "role"),
    "message_edit": ("body", "raw_json", "mentions_json", "mention_persons_json"),
    "message_delete": ("raw_json",),
    "message_reaction": ("raw_json",),
    "social_item": ("caption", "alt_text", "location", "media_ref"),
    "social_item_count": ("likes", "comments", "reposts"),
    "social_item_state": ("reason", "place"),
    "social_poll": (
        "latest_reel_media",
        "media_count",
        "total_clips_count",
        "cursor",
        "end_reason",
    ),
    "fetched_pages": ("blob_key", "provenance"),
    "presence_fixes": ("lat", "lng", "address", "speed_kmh", "accuracy_m", "battery"),
    "platform_observation": ("payload", "coverage"),
    "presence_stays": ("lat", "lng", "radius_m", "fix_count", "place_id", "address"),
    "presence_trips": ("distance_m", "avg_speed_kmh", "fix_count", "sequence", "corridor_id"),
    "presence_derived_places": ("lat", "lng", "radius_m", "place_confidence", "label"),
    "presence_corridors": ("sequence", "sample_count"),
    "presence_occupancy": ("dwell_ms",),
    "presence_place_rhythm": (
        "mean_arrival_minute",
        "mean_departure_minute",
        "duration_median_ms",
        "duration_mad_ms",
        "sample_count",
    ),
    "rollup_colocation": (
        "lat",
        "lng",
        "radius_m",
        "place_label",
        "at_home_of",
        "homes_unknown",
        "stay_count",
    ),
    "rollup_outing": ("lat", "lng", "place_label", "district", "city"),
    "rollup_daybook": (
        "stays",
        "stay_ms",
        "home_ms",
        "colocation_ms",
        "with_persons",
        "outings",
        "rooms",
        "messages",
        "reactions",
        "items_posted",
    ),
    "rollup_tie": (
        "replies_ab",
        "replies_ba",
        "mentions_ab",
        "mentions_ba",
        "reactions_ab",
        "reactions_ba",
        "colocation_ms",
    ),
    "rollup_response": (
        "replies",
        "reactions",
        "edits",
        "follows",
        "responders",
        "named_persons",
        "intent",
        "outcome",
    ),
}


_SOURCE_CONTENT = {
    "activity_event": ("event", "activity", "title"),
    "activity_session": ("activity", "title", "valid_from", "valid_to"),
    "rollup_coplay": ("activity", "title", "valid_from", "valid_to"),
    **_IN_PLACE_CONTENT,
    "nora_act": ("act_kind", "destination"),
    "nora_act_outcome": ("verdict", "result"),
    "nora_pass_output": ("output_kind", "content"),
    "graph_deed": ("pass_id", "room_key", "revision", "text", "outcome", "incomplete",
                   "needs_answer"),
    "computer_events": ("phase", "tool", "path", "status", "request", "result", "output_ref"),
    "tool_call_log": ("tool_name", "tool_input", "tool_result"),
    "watch_result": ("content_hash",),
    "presence_event": ("event", "episode_ts", "at_ts", "source_healthy"),
    "forget_request": ("targets", "delete_now"),
    "dispute": ("claim_id",),
    "intention_stop": ("intention_id",),
    "claim_support": ("support_count", "last_evidenced_at"),
    "lesson_tally": ("claim_id", "support", "contradiction"),
    "intention_verdict": ("intention_id", "ending", "ended_at", "witness_id",
                          "form", "owed_to", "condition_form"),
}

def content_digest(source: str, row: RowData) -> str:
    columns = _SOURCE_CONTENT.get(source)
    if columns is None:
        columns = next(fields for table, fields in _CONTENT.items() if table.name == source)
    content = {name: row[name] for name in columns}
    encoded = json.dumps(
        content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str,
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def visible_to_reads(
    table: FromClause, *, registry_at: FromClause | None = None,
    registry_state: str = "live",
) -> sa.ColumnElement[bool]:
    """Visibility for a registered row on a subject-facing read or tally."""
    c = table.c
    identity = c.graph_id if "graph_id" in c else c.id
    registry = (registry_at if registry_at is not None else REGISTRY.alias()).c
    claim = CLAIM.alias().c
    excluded_claim_states = ("hidden", "tombstoned") if registry_at is None else ("hidden",)
    request = FORGET_REQUEST.alias().c
    targets: list[sa.ColumnElement[str]] = [identity]
    if "support_count" in c or "contradiction" in c:
        targets.append(c.claim_id)
    return sa.and_(
        sa.exists().where(
            registry.id == identity, registry.unit == c.unit, registry.state == registry_state,
        ),
        ~sa.exists().where(
            claim.id.in_(targets), claim.unit == c.unit, claim.state.in_(excluded_claim_states),
        ),
        ~sa.exists().where(
            request.unit == c.unit, request.state == "live",
            request.targets.overlap(array(targets)),
        ),
        ~sa.func.nora_graph_revoked(c.unit, identity),
    )


async def dependent_claims(conn: AsyncConnection, unit: str, base: str) -> tuple[str, ...]:
    clock_now = sql_clock(conn, None)
    stmt = sa.select(EDGE.c.src_id).distinct().where(
        EDGE.c.unit == unit, EDGE.c.dst_id == base, EDGE.c.state == "live",
        EDGE.c.type.in_(("draws_on", "rests_on")),
    )
    if clock_now is not None:
        stmt = stmt.where(EDGE.c.asserted_at <= clock_now)
    return tuple(await conn.scalars(stmt.order_by(EDGE.c.src_id)))


#: The state a revision stamps on its base. An entity's lifecycle has no
#: superseded state (graph.md «Five kinds»), so `replaces` alone records
#: that the base was replaced.
_SUCCESSOR: dict[sa.Table, str | None] = {
    ENTITY: None,
    CLAIM: "superseded",
    INTENTION: "superseded",
    EDGE: "superseded",
}


class GraphWriteError(Exception):
    """An admission transaction failed, possibly during commit."""

    def __init__(self, *, commit_uncertain: bool) -> None:
        self.commit_uncertain = commit_uncertain


def pointer_id(unit: str, kind: str, ref: str) -> str:
    # Room refs may be phone numbers or account UUIDs. Graph ids reach the model.
    key = hashlib.sha256(ref.encode()).hexdigest() if kind == "room" else ref
    return f"{unit}:{kind}:{key}"


def room_hub_ref(room: str) -> str:
    """The ref of a recorded room's hub: hubs are keyed by the room's bare id."""
    return split_room(room)[1]


async def followed_room_hub(
    conn: AsyncConnection, unit: str, room: str | None, sources: Sequence[str],
) -> str | None:
    """An aggregate is about its room's hub only when a row it rests on is. Each item's
    registration decides whether its room may have a hub, so an aggregate never decides again."""
    if not room or not sources:
        return None
    hub = pointer_id(unit, "room", room_hub_ref(room))
    e = EDGE.c
    linked = await conn.scalar(sa.select(sa.exists().where(
        e.unit == unit, e.src_id.in_(tuple(sources)), e.dst_id == hub,
        e.type == "about", e.state == "live",
        # Two rooms can share a bare id; an edge recorded before the platform names only that.
        e.origin_room.in_((room, room_hub_ref(room))),
    )))
    return hub if linked else None


async def _insert_computed_in(
    conn: AsyncConnection, table: sa.Table, rows: list[dict[str, Any]], *,
    historical: bool,
) -> None:
    if not rows:
        return
    fields = tuple(rows[0])
    payload = [
        {key: value.isoformat() if isinstance(value, datetime) else value
         for key, value in row.items()}
        for row in rows
    ]
    data = sa.func.jsonb_to_recordset(sa.bindparam("rows", type_=JSONB)).table_valued(
        *(sa.column(key, table.c[key].type) for key in fields),
    ).render_derived(with_types=True)
    await _insert_computed_query_in(
        conn, table, data, historical=historical, params={"rows": payload},
    )


async def _insert_computed_query_in(
    conn: AsyncConnection, table: sa.Table, data: FromClause, *, historical: bool,
    params: Mapping[str, Any] | None = None,
) -> None:
    fields = tuple(data.c.keys())
    query = sa.select(*data.c)
    if table is EDGE:
        endpoint = ENTITY.c
        query = query.join(ENTITY, sa.and_(
            endpoint.id == data.c.dst_id, endpoint.unit == data.c.unit,
            endpoint.state == "admitted",
        ))
    source = query.cte("computed_rows")
    registry_values = {
        "id": source.c.id, "unit": source.c.unit, "kind": sa.literal(table.name),
        "table_name": sa.literal(table.name),
    }
    if historical:
        registry_values["registered_at"] = source.c.asserted_at
    # A unit's own row first: whoever waits for it then holds nothing another writer waits for.
    order = (source.c.pointer_kind != "unit",) if table is ENTITY else ()
    registered = pg_insert(REGISTRY).from_select(
        tuple(registry_values),
        sa.select(*registry_values.values()).order_by(source.c.unit, *order, source.c.id),
    ).on_conflict_do_nothing().returning(REGISTRY.c.id, REGISTRY.c.unit).cte("registered")
    values = {
        **{key: source.c[key] for key in fields},
        "kind": sa.literal(table.name), "basis": sa.literal("computed"),
        "writer": sa.literal("SqlCognitiveGraph"),
        "asserted_at": sa.func.coalesce(source.c.asserted_at, sa.func.clock_timestamp()),
    }
    await conn.execute(sa.insert(table).from_select(tuple(values), sa.select(
        *values.values(),
    ).join(registered, sa.and_(
        registered.c.id == source.c.id, registered.c.unit == source.c.unit,
    ))), params)


class SqlCognitiveGraph:
    """Writes only; the reads a subject makes are their own stores."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(self, table: sa.Table, row: Mapping[str, Any]) -> None:
        """The registry row and the kind row in one transaction."""
        async with self._engine.begin() as conn:
            if table is CLAIM:
                await lock_claim_unit(conn, row["unit"])
            await self._insert(conn, table, row)

    @staticmethod
    async def identity_pointer_in(conn: AsyncConnection, unit: str, identity: str) -> str | None:
        entity = ENTITY.c
        query = sa.select(entity.id).where(
            entity.unit == unit, entity.pointer_kind == "identity", entity.pointer_ref == identity,
            entity.state == "admitted",
        ).order_by(entity.id).limit(1)
        if existing := cast(str | None, await conn.scalar(query)):
            return existing
        await SqlCognitiveGraph.pointers_in(conn, {(unit, "identity", identity)})
        return cast(str | None, await conn.scalar(query))

    @staticmethod
    async def pointers_in(
        conn: AsyncConnection, pointers: set[tuple[str, str, str]], *,
        historical_at: datetime | None = None,
    ) -> None:
        await _insert_computed_in(conn, ENTITY, [
            {
                "id": pointer_id(unit, kind, ref), "unit": unit,
                "name": "room" if kind == "room" else ref, "pointer_kind": kind, "pointer_ref": ref,
                "origin_room": ref if kind == "room" else None,
                "identities": [ref] if kind == "identity" else [],
                "state": "admitted", "exposure": "internal", "asserted_at": historical_at,
            }
            for unit, kind, ref in sorted(pointers)
        ], historical=historical_at is not None)

    @staticmethod
    async def item_about_in(
        conn: AsyncConnection, edges: FromClause, *, historical: bool = False,
    ) -> None:
        await _insert_computed_query_in(conn, EDGE, edges, historical=historical)

    @staticmethod
    async def _insert(
        conn: AsyncConnection, table: sa.Table, row: Mapping[str, Any],
    ) -> None:
        await conn.execute(
            sa.insert(REGISTRY).values(
                id=row["id"], kind=row["kind"], unit=row["unit"], table_name=table.name,
            )
        )
        try:
            await conn.execute(sa.insert(table).values(dict(row)))
        except sa.exc.IntegrityError as exc:
            orig = getattr(exc, "orig", None)
            driver = getattr(orig, "orig", None) or orig
            name = (
                getattr(driver, "constraint_name", None)
                or getattr(getattr(driver, "diag", None), "constraint_name", "")
            )
            if row.get("replaces") is not None and name == f"uq_{table.name}_replaces":
                raise StaleBaseError(str(row["replaces"])) from exc
            raise

    async def revise(self, table: sa.Table, row: Mapping[str, Any]) -> None:
        """Append a revision and mark the replaced row in one transaction."""
        async with self._engine.begin() as conn:
            if table is CLAIM:
                await lock_claim_unit(conn, row["unit"])
            await self._revise(conn, table, row)

    async def _revise(
        self, conn: AsyncConnection, table: sa.Table, row: Mapping[str, Any],
    ) -> None:
        hidden = False
        if table is CLAIM:
            hidden = await conn.scalar(sa.select(CLAIM.c.state).where(
                CLAIM.c.id == row["replaces"], CLAIM.c.unit == row["unit"],
            ).with_for_update()) == "hidden"
            if hidden and row["state"] == "live":
                row = dict(row, state="hidden")
        await self._insert(conn, table, row)
        successor = _SUCCESSOR[table]
        if successor is not None and not hidden:
            await conn.execute(
                sa.update(table)
                .where(table.c.id == row["replaces"], table.c.unit == row["unit"])
                .values(state=successor)
            )

    async def write_admission(
        self,
        table: sa.Table,
        row: Mapping[str, Any],
        edges: Sequence[Mapping[str, Any]],
        *,
        base_state: str | None = None,
        retire: bool = False,
        merge: tuple[str, str] | None = None,
        topics: Sequence[AdmissionTopic] = (),
        before_lock: Callable[[AsyncConnection], Awaitable[None]] | None = None,
        before_write: Callable[[AsyncConnection], Awaitable[None]] | None = None,
        after_write: Callable[[AsyncConnection], Awaitable[None]] | None = None,
        within: AsyncConnection | None = None,
    ) -> None:
        """Write a model proposal and all its edges as one graph transaction, or as part of the
        one open on `within`. `before_lock` takes the locks that come before the unit's."""
        committing = False
        try:
            async with self._engine.begin() if within is None else nullcontext(within) as conn:
                if before_lock is not None:
                    await before_lock(conn)
                if table is CLAIM:
                    await lock_claim_unit(conn, row["unit"])
                if before_write is not None:
                    await before_write(conn)
                for topic in topics:
                    if topic.base_state is None:
                        await self._insert(conn, ENTITY, topic.row)
                    else:
                        await self._admission_base(conn, ENTITY, topic.row, topic.base_state)
                        await self._revise(conn, ENTITY, topic.row)
                    for edge in topic.edges:
                        await self._insert(conn, EDGE, edge)
                if merge is not None:
                    await self._merge(conn, row, merge)
                if base_state is None:
                    await self._insert(conn, table, row)
                else:
                    base = await self._admission_base(conn, table, row, base_state)
                    if retire:
                        row = dict(base) | dict(row)
                    await self._revise(conn, table, row)
                for edge in edges:
                    await self._insert(conn, EDGE, edge)
                if after_write is not None:
                    await after_write(conn)
                committing = True
        except sa.exc.SQLAlchemyError as exc:
            raise GraphWriteError(commit_uncertain=committing) from exc

    @staticmethod
    async def _admission_base(
        conn: AsyncConnection, table: sa.Table, row: Mapping[str, Any], state: str,
    ) -> sa.RowMapping:
        unit, base_id = row["unit"], row["replaces"]
        current = (await conn.execute(
            sa.select(table).where(table.c.unit == unit, table.c.id == base_id).with_for_update()
        )).mappings().one_or_none()
        if current is not None and current["state"] == state:
            return current
        successor = await conn.scalar(
            sa.select(table.c.id).where(table.c.unit == unit, table.c.replaces == base_id)
        )
        if successor is not None:
            raise StaleBaseError(str(base_id))
        raise GraphWriteError(commit_uncertain=False)

    @staticmethod
    async def _merge(
        conn: AsyncConnection, edge: Mapping[str, Any], endpoints: tuple[str, str],
    ) -> None:
        unit = edge["unit"]
        locked = (await conn.execute(
            sa.select(ENTITY.c.id, ENTITY.c.state, ENTITY.c.basis, ENTITY.c.pointer_kind)
            .where(ENTITY.c.unit == unit, ENTITY.c.id.in_(endpoints))
            .order_by(ENTITY.c.id).with_for_update()
        )).all()
        replaced = await conn.scalar(
            sa.select(ENTITY.c.replaces)
            .where(ENTITY.c.unit == unit, ENTITY.c.replaces.in_(endpoints))
            .order_by(ENTITY.c.replaces).limit(1)
        )
        if replaced is not None:
            raise StaleBaseError(replaced)
        if len(locked) != 2 or any(
            row.state != "admitted" or row.basis != "inferred" or row.pointer_kind is not None
            for row in locked
        ):
            raise GraphWriteError(commit_uncertain=False)
        await conn.execute(
            sa.update(ENTITY).where(ENTITY.c.unit == unit, ENTITY.c.id == endpoints[0])
            .values(
                state="merged", exposure=edge["exposure"], lineage=edge["lineage"],
                origin_room=edge["origin_room"],
            )
        )

    async def end_intention_in(
        self, conn: AsyncConnection, intention: RowData, ending: str, *,
        witness_id: str, witness_at: datetime, witness_scope: Mapping[str, Any],
        witness_source: str, pass_id: str | None = None, writer: str = "ConditionMatcher",
    ) -> None:
        origin = witness_scope.get("origin_room") or witness_scope.get("conversation_id")
        platform = witness_scope.get("platform")
        if origin and platform and split_room(origin)[0] is None:
            origin = room_key(platform, origin)
        lineage = Lineage.from_json(witness_scope["lineage"], origin=origin)
        if not lineage.sections:
            lineage = Lineage.from_json(witness_scope.get("build_lineage"), origin=origin)
        is_dm = witness_scope.get("conversation_type") == "dm"
        lineage = source_lineage(
            witness_source, origin=origin, lineage=lineage,
            unit_pass=intention["origin_room"] is None or is_dm, is_dm=is_dm,
        )
        witness_exposure = witness_scope["exposure"]
        # Nora's own delivery into the intention's room tells nothing that room did not hear.
        if (
            witness_source == "nora_act_outcome" and witness_exposure == "internal"
            and witness_scope.get("act_kind") == "delivery"
            and witness_scope.get("verdict") == "done"
            and _same_room(witness_scope.get("destination"), intention["origin_room"])
        ):
            witness_exposure = intention["exposure"]
        inputs = (
            InputScope(intention["exposure"], Lineage.from_json(intention["lineage"])),
            InputScope(witness_exposure, lineage),
        )
        scope = inherited_scope(inputs, build_lineage=Lineage(), minimum="external")
        edge = inherited_scope(inputs, build_lineage=Lineage(), minimum="internal")
        unit, intention_id = intention["unit"], intention["id"]
        clock = self._engine.get_execution_options().get("semantic_clock")
        stamp = clock() if clock is not None else sa.func.clock_timestamp()
        ended = await conn.scalar(sa.update(INTENTION).where(
            INTENTION.c.unit == unit, INTENTION.c.id == intention_id, INTENTION.c.state == "open",
        ).values(
            state="ended", ending=ending, ended_at=stamp,
            exposure=scope.exposure, lineage=scope.lineage.to_json(),
        ).returning(INTENTION.c.ended_at))
        if ended is None:
            return
        await self._insert(conn, EDGE, {
            "id": f"edge:{uuid4().hex}", "unit": unit, "kind": "edge",
            "src_id": intention_id, "dst_id": witness_id, "type": "closed_by",
            "basis": "computed", "state": "live", "writer": writer,
            # The closing pass, in the update's transaction: what it wrote is attributable.
            "pass": pass_id,
            "origin_room": intention["origin_room"], "occurred_at": witness_at,
            "asserted_at": ended, "identities": intention["identities"],
            "exposure": edge.exposure, "lineage": edge.lineage.to_json(),
        })
        await self._retire_watches(conn, intention)

    async def end_intention_by_clock_in(
        self, conn: AsyncConnection, intention: RowData, ending: str, *, ended_at: datetime,
        room: str | None,
    ) -> None:
        row = INTENTION.c
        locked = sa.select(row.id).where(
            row.unit == intention["unit"], row.id == intention["id"], row.state == "open",
        ).with_for_update(skip_locked=True)
        if await conn.scalar(locked) is None or (room is not None and await room_held(conn, room)):
            return
        await conn.execute(sa.update(INTENTION).where(
            row.unit == intention["unit"], row.id == intention["id"],
        ).values(state="ended", ending=ending, ended_at=ended_at))
        await self._retire_watches(conn, intention)

    @staticmethod
    async def _retire_watches(conn: AsyncConnection, intention: RowData) -> None:
        if intention["form"] == "maintain":
            await conn.execute(sa.update(EDGE).where(
                EDGE.c.unit == intention["unit"], EDGE.c.src_id == intention["id"],
                EDGE.c.type == "watches", EDGE.c.state == "live",
            ).values(state="retired"))

    async def aggregate_planes(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        *,
        unit: str | None,
        key: tuple[Any, ...],
        occurred_at: datetime | None,
        asserted_at: datetime,
        interval: tuple[datetime, datetime] | None = None,
        identity_interval: tuple[datetime, datetime] | None = None,
        identities: Iterable[str] = (),
        room: str | None = None,
        minimum: Exposure = "external",
        build_lineage: Any = None,
        inputs: Iterable[RowData | InputScope] = (),
        revisions: Mapping[str, Any] | None = None,
        register: bool = True,
    ) -> dict[str, Any]:
        """Prepare aggregate planes and register their identity in the caller's transaction."""
        def input_scope(row: RowData | InputScope) -> InputScope:
            if isinstance(row, InputScope):
                return row
            return InputScope(row["exposure"], Lineage.from_json(row["lineage"]))

        scope = inherited_scope(
            (input_scope(row) for row in inputs),
            build_lineage=Lineage.from_json(build_lineage),
            minimum=minimum,
        )
        graph_id = None
        if unit is not None:
            graph_id = aggregate_graph_id(table.name, key, identity_interval or interval)
        if graph_id is not None and unit is not None and register:
            await self.register_aggregate_in(conn, table, graph_id=graph_id, unit=unit)
        return {
            "graph_id": graph_id,
            "unit": unit,
            "state": "live",
            identities_column(table.name): sorted(set(identities)),
            "exposure": scope.exposure,
            "lineage": scope.lineage.to_json(),
            "origin_room": room,
            "occurred_at": occurred_at,
            "asserted_at": asserted_at,
            "valid_from": interval[0] if interval else None,
            "valid_to": interval[1] if interval else None,
            **(revisions or {}),
        }

    @staticmethod
    async def register_aggregate_in(
        conn: AsyncConnection, table: sa.Table, *, graph_id: str, unit: str,
    ) -> None:
        """Register an aggregate's identity, or bring a tombstoned one back."""
        stmt = pg_insert(REGISTRY).values(
            id=graph_id, unit=unit, kind="aggregate", table_name=table.name,
        )
        await conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["id", "unit"],
                set_={
                    "state": "live", "content_hash": None,
                    "tombstoned_at": None, "occurred_at": None,
                },
                where=(REGISTRY.c.kind == "aggregate") & (REGISTRY.c.state == "tombstoned"),
            )
        )

    async def tombstone(
        self,
        table: sa.Table,
        *,
        row_id: str,
        unit: str,
        content_hash: str,
    ) -> None:
        """Tombstone the registry and kind row together, retaining the edge endpoint."""
        async with self._engine.begin() as conn:
            await self.tombstone_in(
                conn,
                table,
                row_id=row_id,
                unit=unit,
                content_hash=content_hash,
            )

    async def tombstone_in(
        self,
        conn: AsyncConnection,
        table: sa.Table,
        *,
        row_id: str,
        unit: str,
        content_hash: str,
    ) -> None:
        """Tombstone within an existing source transaction."""
        if table is CLAIM:
            await lock_claim_unit(conn, unit)
        if table in _CONTENT:
            identity = table.c.id
            clear = dict.fromkeys(_CONTENT[table], sa.null())
        elif "graph_id" in table.c and table.name in _IN_PLACE_CONTENT:
            identity = table.c.graph_id
            clear = dict.fromkeys(_IN_PLACE_CONTENT[table.name], sa.null())
        else:
            raise ValueError(f"cannot tombstone {table.name}")
        await conn.execute(
            sa.update(REGISTRY)
            .where(REGISTRY.c.id == row_id, REGISTRY.c.unit == unit)
            .values(
                state="tombstoned",
                content_hash=content_hash,
                tombstoned_at=sa.func.now(),
                occurred_at=sa.select(table.c.occurred_at).where(
                    identity == row_id, table.c.unit == unit,
                ).limit(1).scalar_subquery(),
            )
        )
        await conn.execute(
            sa.update(table)
            .where(identity == row_id, table.c.unit == unit)
            .values(state="tombstoned", **clear)
        )


def _same_room(destination: str | None, room: str | None) -> bool:
    """Whether the destination is the room: one full reference, `platform:id`, both name."""
    if destination is None or split_room(destination)[0] is None:
        return False
    return destination == room
