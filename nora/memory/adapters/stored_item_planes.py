"""Place retained item pages using native columns and resolved policy keys."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql import FromClause, Select

from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.item_registration import RegistrationScope, item_graph_id_in
from nora.infra.sql.schema import MESSAGES, SOCIAL_ITEM
from nora.memory.domain.registration import BACKFILL_ITEM_SOURCES

_CLOCK = sa.DateTime(timezone=True)
_TOUCH = frozenset({"message_edit", "message_reaction", "message_delete"})
_SOCIAL_CHILD = frozenset({"social_item_state", "social_item_count"})


def _signature(name: str, page: FromClause) -> FromClause:
    c = page.c
    source = page
    extra = ()
    if name == "messages":
        account = sa.case((c.person_id.is_(None) & (c.is_nora == 0), c.sender_id))
        fields = (c.platform, c.conversation_id, c.person_id, account)
    elif name in _TOUCH:
        m = MESSAGES.c
        source = page.join(MESSAGES, c.message_id == m.id)
        person = m.person_id if name == "message_edit" else c.person_id
        fields = (m.platform, m.conversation_id, person)
    elif name == "media_item":
        m = MESSAGES.c
        source = page.join(MESSAGES, c.message_id == m.id)
        fields = (m.platform, m.conversation_id, m.person_id)
        extra = (
            m.ts.label("_parent_ts"), m.created_at.label("_parent_created_at"),
            m.lineage.label("_parent_lineage"),
        )
    elif name == "platform_observation":
        fields = (c.platform, c.conversation_id, c.actor_id, c.target_author_id)
    elif name == "fetched_pages":
        fields = (c.conversation_id,)
    elif name == "source_health":
        fields = (c.source, c.scope)
    elif name in _SOCIAL_CHILD:
        i = SOCIAL_ITEM.c
        parents = sa.select(i.network, i.item_id, i.person).where(
            sa.tuple_(i.network, i.item_id).in_(sa.select(c.network, c.item_id)),
        ).ext(distinct_on(i.network, i.item_id)).order_by(i.network, i.item_id, i.id).subquery()
        source = page.outerjoin(parents, (c.network == parents.c.network)
                                & (c.item_id == parents.c.item_id))
        fields = (parents.c.person,)
    else:
        fields = (c.person,)
    return sa.select(
        *c, *extra, sa.func.jsonb_build_array(*fields).label("scope_key"),
    ).select_from(source).cte("item_context")


def _clocks(name: str, c: Any) -> tuple[sa.ColumnElement, sa.ColumnElement]:
    if name == "media_item":
        return sa.func.to_timestamp(sa.cast(c["_parent_ts"], sa.Numeric) / 1000), sa.cast(
            c["_parent_created_at"], _CLOCK,
        )
    field = {
        "source_health": "at_ms", "social_item": "taken_at", "social_item_count": "recorded_at",
        "social_item_state": "recorded_at", "social_poll": "recorded_at",
        "fetched_pages": "fetched_at", "platform_observation": "occurred_ms",
    }.get(name, "ts")
    observed = c[field]
    if name == "platform_observation":
        observed = sa.func.coalesce(observed, c.received_ms)
    if field.endswith("_ms") or field == "ts":
        observed = sa.func.to_timestamp(sa.cast(observed, sa.Numeric) / 1000)
    asserted = {
        "messages": "created_at", "message_reaction": "created_at", "message_delete": "created_at",
        "fetched_pages": "fetched_at",
    }.get(name, "recorded_at")
    return observed, sa.cast(c[asserted], _CLOCK)


@dataclass(frozen=True, slots=True)
class ItemPage:
    cursor: tuple[Any, ...]
    size: int
    signatures: list[list[Any]]


async def item_page(
    conn: AsyncConnection, name: str, keys: tuple[str, ...], page: Select[Any],
) -> ItemPage | None:
    locked = page.cte("item_page")
    context = _signature(name, locked)
    tail = sa.select(*(locked.c[k] for k in keys)).order_by(
        *(locked.c[k].desc() for k in keys),
    ).limit(1).subquery()
    stats = sa.select(
        sa.func.count().label("size"),
        sa.func.jsonb_agg(sa.distinct(context.c.scope_key)).label("signatures"),
    ).subquery()
    result = (await conn.execute(sa.select(*tail.c, *stats.c).select_from(
        tail.join(stats, sa.true()),
    ))).one_or_none()
    if result is None:
        return None
    return ItemPage(tuple(result._mapping[k] for k in keys), result.size, result.signatures)


class ItemPlanes:
    def __init__(self, scope: RegistrationScope) -> None:
        self.scope = scope
        self._placements: dict[tuple[str, tuple[Any, ...]], list[dict[str, Any]]] = {}

    async def _place(self, name: str, fields: tuple[Any, ...]) -> list[dict[str, Any]]:
        key = (name, fields)
        if key in self._placements:
            return self._placements[key]
        room = None
        people: Sequence[str | None] = ()
        if name in {"messages", "media_item", "platform_observation", *_TOUCH}:
            platform, room, *sender = fields
            unit = self.scope.room_unit(platform, room)
            units = (unit,) if unit else ()
            if name == "messages":
                people = (sender[0] or await self.scope.person_id(platform, sender[1]),)
            elif name == "platform_observation":
                people = [await self.scope.person_id(platform, account) for account in sender]
            else:
                people = sender
        elif name == "fetched_pages":
            room, = fields
            unit = self.scope.unqualified_room_unit(room)
            units = (unit,) if unit else ()
        elif name == "source_health":
            units = await self.scope.health_units(*fields)
        else:
            person, = fields
            units = await self.scope.person_units(person) if person else ()
            people = (person,)
        placed = [
            {"scope_key": fields, "unit": unit, "origins": room, "ordinal": index,
                 "people": sorted({person for person in people if person})}
            for index, unit in enumerate(units)
        ]
        if len(self._placements) >= 2000:
            self._placements.clear()
        self._placements[key] = placed
        return placed

    async def register(
        self, conn: AsyncConnection, table: sa.Table, keys: tuple[str, ...], page: Select[Any],
        batch: ItemPage,
    ) -> tuple[int, int]:
        placements = [value for signature in batch.signatures
                      for value in await self._place(table.name, tuple(signature))]
        if not placements:
            return 0, batch.size
        fanout = any(place["ordinal"] > 0 for place in placements)
        context = _signature(table.name, page.cte("item_page"))
        source = _placed(table, keys, context, placements, fanout=fanout)
        count, originals, pointers = (await conn.execute(
            _write_page(table, keys, source, fanout=fanout),
        )).one()
        if pointers:
            await self.scope.write_stored_about_in(conn, pointers)
        return count, batch.size - originals


def _placed(
    table: sa.Table, keys: tuple[str, ...], context: FromClause, choices: list[dict[str, Any]], *,
    fanout: bool,
) -> FromClause:
    p = sa.func.jsonb_to_recordset(sa.literal(choices, type_=JSONB)).table_valued(
        sa.column("scope_key", JSONB), sa.column("unit", sa.Text),
        sa.column("origins", sa.Text), sa.column("ordinal", sa.Integer),
        sa.column("people", ARRAY(sa.Text)),
    ).render_derived(with_types=True)
    c = context.c
    occurred, asserted = _clocks(table.name, c)
    names = set(keys) | {"unit", "identities", "origin_room", "occurred_at",
                         "valid_from", "asserted_at", "writer", "exposure", "graph_id",
                         "lineage"}
    pointer_columns = {"is_nora", "mention_persons_json"} & set(c.keys())
    preserve = set(table.c.keys()) if fanout else pointer_columns
    columns = {col.name: c[col.name] for col in table.columns
               if col.name in preserve and col.name not in names}
    if fanout and len(keys) == 1:
        key, = keys
        sequence = table.autoincrement_column
        generated = (sa.func.nextval(sa.func.pg_get_serial_sequence(table.name, sequence.name))
                     if sequence is not None else sa.func.gen_random_uuid())
        owned = sa.case((p.c.ordinal == 0, c[key]), else_=generated)
        columns[key] = sa.cast(owned, table.c[key].type)
    else:
        columns.update({name: c[name] for name in keys})
    source = BACKFILL_ITEM_SOURCES[table.name]
    if table.name == "messages":
        lineage = sa.func.jsonb_build_array(sa.func.jsonb_build_array(
            "message", None, c.platform + ":" + c.conversation_id,
        ))
    elif table.name == "media_item":
        lineage = c["_parent_lineage"]
    else:
        lineage = sa.cast(sa.literal({}, type_=JSONB), JSONB)
    row = sa.select(
        *(value.label(name) for name, value in columns.items()),
        *(c[name].label(f"source_{name}") for name in keys),
        p.c.ordinal, p.c.unit, p.c.people.label("identities"), p.c.origins.label("origin_room"),
        lineage.label("lineage"),
        occurred.label("occurred_at"), occurred.label("valid_from"), asserted.label("asserted_at"),
        sa.literal(source.writer).label("writer"), sa.literal(source.exposure).label("exposure"),
    ).select_from(context.join(p, c.scope_key == p.c.scope_key)).cte("placed_items")
    return sa.select(
        *row.c, item_graph_id_in(table.name, (row.c[name] for name in keys), row.c.unit)
        .label("graph_id"),
    ).cte("identified_items")


def _write_page(
    table: sa.Table, keys: tuple[str, ...], source: FromClause, *, fanout: bool,
) -> Select[Any]:
    c = source.c
    registered = pg_insert(REGISTRY).from_select(
        ("id", "unit", "kind", "table_name"),
        sa.select(c.graph_id, c.unit, sa.literal("item"), sa.literal(table.name)),
    ).on_conflict_do_nothing(index_elements=["id", "unit"]).returning(
        REGISTRY.c.id, REGISTRY.c.unit,
    ).cte("item_registry")
    ready = sa.select(*c).select_from(source.outerjoin(
        registered, (registered.c.id == c.graph_id) & (registered.c.unit == c.unit),
    )).cte("item_ready")
    c = ready.c
    planes = ("unit", "graph_id", "identities", "origin_room", "lineage", "occurred_at",
              "valid_from", "asserted_at", "writer", "exposure")
    updated = sa.update(table).where(
        c.ordinal == 0, *(table.c[name] == c[f"source_{name}"] for name in keys),
    ).values({name: c[name] for name in planes}).cte("placed_originals")
    # The range cursor never visits the copies, which already have a unit.
    counts = sa.select(sa.func.count(), sa.func.count().filter(c.ordinal == 0)).add_cte(updated)
    if fanout:
        columns = tuple(col.name for col in table.c if col.computed is None)
        copies = sa.insert(table).from_select(
            columns, sa.select(*(c[name] for name in columns)).where(c.ordinal > 0),
        ).cte("placed_copies")
        counts = counts.add_cte(copies)
    if table.name == "source_health":
        return counts.add_columns(sa.null()).select_from(ready)
    mentioned = (
        sa.func.coalesce(sa.cast(c.mention_persons_json, JSONB), sa.literal([], type_=JSONB))
        if table.name in {"messages", "message_edit"} else sa.literal([], type_=JSONB)
    )
    people = sa.func.to_jsonb(c.identities).op("||")(mentioned)
    fields = {
        "graph_id": c.graph_id, "unit": c.unit, "people": people, "room": c.origin_room,
        "occurred_at": c.occurred_at, "asserted_at": c.asserted_at,
        "own": c.is_nora != 0 if table.name == "messages" else sa.false(),
    }
    pointers = sa.func.jsonb_agg(sa.func.jsonb_build_object(
        *(part for name, value in fields.items() for part in (sa.cast(name, sa.Text), value)),
    ))
    return counts.add_columns(pointers).select_from(ready)
