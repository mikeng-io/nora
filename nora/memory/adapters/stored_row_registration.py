"""Register existing source rows in bounded Postgres transactions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql import Select

from nora.infra.sql.aggregate_writes import AggregateWrites
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph
from nora.infra.sql.graph_revocations import visible_message_parent, visible_unregistered_row
from nora.infra.sql.history import HISTORY_TABLES, copy_versions, relink_versions
from nora.infra.sql.item_registration import RegistrationScope
from nora.infra.sql.schema import (
    MESSAGES,
    METADATA,
    PRESENCE_FIXES,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROW_HISTORY,
    SOURCE_HEALTH,
)
from nora.memory.adapters.stored_aggregate_inputs import AggregateInputs
from nora.memory.adapters.stored_aggregate_planes import AggregatePlanes
from nora.memory.adapters.stored_item_planes import ItemPlanes, item_page
from nora.memory.app.register_stored_rows import TableRegistration
from nora.memory.domain.registration import BACKFILL_AGGREGATE_FAMILIES, BACKFILL_ITEM_SOURCES

Rows = Sequence[RowData]
Progress = Callable[[str, int], None]


def _key(table: sa.Table) -> tuple[str, ...]:
    return ("circle_id", "place_id") if table is PRESENCE_PLACES else tuple(
        col.name for col in table.primary_key
    )


async def _register_keys(
    conn: AsyncConnection, table: sa.Table, rows: Sequence[RowData],
) -> None:
    records = sa.func.unnest(
        sa.bindparam("graph_ids", type_=ARRAY(sa.Text)),
        sa.bindparam("units", type_=ARRAY(sa.Text)),
    ).table_valued("id", "unit").render_derived()
    registry = pg_insert(REGISTRY).from_select(
        ("id", "unit", "kind", "table_name"),
        sa.select(records.c.id, records.c.unit, sa.literal("aggregate"), sa.literal(table.name)),
    ).on_conflict_do_update(
        index_elements=["id", "unit"],
        set_={"state": "live", "content_hash": None, "tombstoned_at": None, "occurred_at": None},
        where=(REGISTRY.c.kind == "aggregate") & (REGISTRY.c.state == "tombstoned"),
    )
    # The registry's history must predate the source row that references it.
    pairs = sorted({(row["graph_id"], row["unit"]) for row in rows})
    graph_ids, units = zip(*pairs, strict=True)
    await conn.execute(registry, {"graph_ids": list(graph_ids), "units": list(units)})



async def _update_rows(
    conn: AsyncConnection, table: sa.Table, keys: tuple[str, ...], rows: Sequence[RowData],
) -> None:
    key_columns = {f"_source_{name}": table.c[name].type for name in keys}
    shared = {
        name: value for name, value in rows[0].items()
        if name not in key_columns and all(row[name] == value for row in rows)
    }
    plane_columns = {
        name: table.c[name].type for name in rows[0]
        if name not in key_columns and name not in shared
    }
    columns = key_columns | plane_columns
    payload = [
        {name: row[name].isoformat() if isinstance(row[name], datetime) else row[name]
         for name in columns}
        for row in rows
    ]
    records = sa.func.jsonb_to_recordset(sa.bindparam("items", type_=JSONB)).table_valued(
        *(sa.column(name, type_) for name, type_ in columns.items()),
    ).render_derived(with_types=True)
    update = sa.update(table).where(
        *(table.c[name] == records.c[f"_source_{name}"] for name in keys),
    ).values({**shared, **{name: records.c[name] for name in plane_columns}})
    await conn.execute(update, {"items": payload})


async def _insert_copies(conn: AsyncConnection, table: sa.Table, rows: list[dict]) -> None:
    fields = tuple(key for key in rows[0] if table.c[key].computed is None)
    data = sa.func.jsonb_to_recordset(sa.bindparam("copies", type_=JSONB)).table_valued(
        *(sa.column(key, table.c[key].type) for key in fields),
    ).render_derived(with_types=True)
    await conn.execute(sa.insert(table).from_select(fields, sa.select(*data.c)), {
        "copies": [
            {key: value.isoformat() if isinstance(value, datetime) else value
             for key, value in row.items() if key in fields}
            for row in rows
        ],
    })


#: A copied parent's children, registered before it: a stay links a place, a trip a corridor.
_CHILDREN = {
    "presence_derived_places": (PRESENCE_STAYS, "place_id"),
    "presence_corridors": (PRESENCE_TRIPS, "corridor_id"),
}
#: The column through which a copied stay or trip names its parent.
_LINKS = {child.name: column for child, column in _CHILDREN.values()}


async def _number_copies(conn: AsyncConnection, table: sa.Table, copies: list[dict]) -> None:
    """Take each copy's id before it is written, so its versions and children can name it."""
    if "id" not in table.c:
        return
    serial = sa.func.nextval(sa.func.pg_get_serial_sequence(table.name, "id"))
    ids = await conn.scalars(sa.select(serial).select_from(
        sa.func.generate_series(1, len(copies))))
    for copy, native in zip(copies, ids.all(), strict=True):
        copy["id"] = native


async def _hold_copies_as_sources(
    conn: AsyncConnection, table: sa.Table, sources: list[RowData], copies: list[dict],
) -> None:
    """Give each copy its source's versions, under its own key, scope and unit's parents."""
    keys = HISTORY_TABLES.get(table.name)
    # A saved place's every unit row is a copy; its unscoped original is deleted, not kept.
    if not isinstance(keys, tuple) or table is PRESENCE_PLACES:
        return
    await copy_versions(conn, table.name, [(
        {key: source[key] for key in keys},
        {key: copy[key] for key in keys},
        {name: copy[name] for name in (*keys, "unit", "graph_id", "kind")},
    ) for source, copy in zip(sources, copies, strict=True)])
    if (column := _LINKS.get(table.name)) is not None:
        await relink_versions(conn, table.name, column, await _unit_parents(
            conn, table, column, sources, copies))


async def _unit_parents(
    conn: AsyncConnection, table: sa.Table, column: str, sources: list[RowData],
    copies: list[dict],
) -> list[dict]:
    """Each parent a source's versions name that has a copy in a copy's unit, as a move."""
    h = ROW_HISTORY.c
    named = sa.cast(h.image[column].astext, sa.Integer)
    held = await conn.execute(sa.select(h.row_key["id"].as_integer(), named).distinct().where(
        h.table_name == table.name, named.is_not(None),
        h.row_key.in_([{"id": source["id"]} for source in sources]),
    ))
    parents: dict[int, set[int]] = defaultdict(set)
    for source, parent in held.all():
        parents[source].add(parent)
    asked = sorted({(copy["unit"], parent) for source, copy in zip(sources, copies, strict=True)
                    for parent in parents[source["id"]]})
    batch = AggregateInputs()
    await batch.span_links(conn, [({column: parent}, unit, False) for unit, parent in asked])
    found = batch.links.get(column, {})
    return [{"unit": unit, "source": parent, "copy": found[index]}
            for index, (unit, parent) in enumerate(asked)
            if index in found and found[index] != parent]


async def _relink_children(
    conn: AsyncConnection, table: sa.Table, sources: list[RowData], copies: list[dict],
) -> None:
    """Point the stays or trips in each copy's unit, and all their versions, at the copy."""
    if table.name not in _CHILDREN:
        return
    child, column = _CHILDREN[table.name]
    moves = [{"unit": copy["unit"], "source": source["id"], "copy": copy["id"]}
             for source, copy in zip(sources, copies, strict=True)]
    m = sa.func.jsonb_to_recordset(sa.bindparam("moves", type_=JSONB)).table_valued(
        sa.column("source", sa.Integer), sa.column("copy", sa.Integer),
        sa.column("unit", sa.Text),
    ).render_derived(with_types=True).c
    c = child.c
    await conn.execute(
        sa.update(child).where(c[column] == m.source, c.unit == m.unit)
        .values({column: m.copy}), {"moves": moves},
    )
    await relink_versions(conn, child.name, column, moves)


async def _place_fixes(
    conn: AsyncConnection, page: Select, memberships: dict[str, tuple[str, ...]],
) -> tuple[int, int, int]:
    table = PRESENCE_FIXES
    p = page.cte("unplaced_fixes")
    c = p.c
    membership = sa.func.jsonb_to_recordset(sa.literal([
        {"person": person, "unit": unit}
        for person, units in memberships.items() for unit in units
    ], type_=JSONB)).table_valued(
        sa.column("person", sa.Text), sa.column("unit", sa.Text),
    ).render_derived(with_types=True)
    units = sa.select(*c, membership.c.unit.label("target_unit")).select_from(
        p.join(membership, membership.c.person == c.person_id),
    ).cte("fix_units")
    u, current = units.c, table.alias().c
    native_key = (u.circle_id, u.person_id, u.ts, u.target_unit)
    uncovered = sa.select(*u).where(~sa.exists().where(
        sa.tuple_(current.circle_id, current.person_id, current.ts, current.unit)
        == sa.tuple_(*native_key),
    )).ext(distinct_on(*native_key)).order_by(*native_key, u.id).subquery()
    d = uncovered.c
    chosen = sa.select(*d, sa.func.row_number().over(
        partition_by=d.id, order_by=d.target_unit,
    ).label("ordinal")).cte("placed_fixes")
    d = chosen.c
    update = sa.update(table).where(table.c.id == d.id, d.ordinal == 1).values(
        unit=d.target_unit,
    ).cte("fix_updates")
    names = tuple(column.name for column in table.c if column.name != "id")
    values = [d.target_unit if name == "unit" else d[name] for name in names]
    copies = sa.insert(table).from_select(
        names, sa.select(*values).where(d.ordinal > 1),
    ).cte("fix_copies")
    registered, written, scoped, total = (await conn.execute(sa.select(
        sa.func.count(), sa.func.count(sa.distinct(d.id)),
        sa.select(sa.func.count(sa.distinct(u.id))).scalar_subquery(),
        sa.select(sa.func.count()).select_from(p).scalar_subquery(),
    ).select_from(chosen).add_cte(update, copies))).one()
    return registered, total - scoped, scoped - written


class SqlStoredRows:
    def __init__(
        self, engine: AsyncEngine, scope: RegistrationScope, *,
        progress: Progress | None = None, progress_every: int = 50_000,
        before_batch: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._engine = engine
        self._scope = scope
        # Reports each step's start, then every `progress_every` rows read.
        self._progress = progress or (lambda step, rows: None)
        self._progress_every = progress_every
        self._before_batch = before_batch
        graph = SqlCognitiveGraph(engine)
        self._items = ItemPlanes(scope)
        self._aggregates = AggregatePlanes(AggregateWrites(graph, None), scope)

    async def register_pointers(self) -> None:
        if self._before_batch is not None:
            await self._before_batch()
        async with self._engine.begin() as conn:
            await self._scope.register_pointers_in(conn)

    async def register_table(self, name: str, *, batch_size: int) -> TableRegistration:
        if name not in BACKFILL_ITEM_SOURCES and name not in BACKFILL_AGGREGATE_FAMILIES:
            raise ValueError(f"not a stored-row registration source: {name}")
        table = METADATA.tables[name]
        keys = _key(table)
        key = sa.tuple_(*(table.c[key] for key in keys))
        stmt = (
            sa.select(table).where(table.c.graph_id.is_(None))
            .order_by(*(table.c[name] for name in keys)).limit(batch_size)
            .with_for_update()
        )
        if "id" in table.c:
            stmt = stmt.where(visible_unregistered_row(table))
        if name in {"message_edit", "message_reaction", "message_delete"}:
            stmt = stmt.where(sa.exists().where(
                MESSAGES.c.id == table.c.message_id, visible_message_parent(),
            ))
        cursor = None
        registered = unscoped = seen = 0
        self._progress(name, seen)
        while True:
            if self._before_batch is not None:
                await self._before_batch()
            async with self._engine.begin() as conn:
                page = stmt if cursor is None else stmt.where(key > cursor)
                if name in BACKFILL_ITEM_SOURCES:
                    items = await item_page(conn, name, keys, page)
                    if items is None:
                        return TableRegistration(registered, unscoped)
                    seen = self._advance(name, seen, items.size)
                    cursor = items.cursor
                    n, outside = await self._items.register(
                        conn, table, keys, page.where(key <= cursor), items,
                    )
                else:
                    batch = (await conn.execute(page)).mappings().all()
                    if not batch:
                        return TableRegistration(registered, unscoped)
                    seen = self._advance(name, seen, len(batch))
                    cursor = tuple(batch[-1][name] for name in keys)
                    n, outside = await self._register_aggregates(conn, table, keys, batch)
                registered += n
                unscoped += outside

    async def _register_aggregates(
        self, conn: AsyncConnection, table: sa.Table, keys: tuple[str, ...], batch: Rows,
    ) -> tuple[int, int]:
        rows = []
        unscoped = 0
        for row in batch:
            units = await self._aggregates.units_for(table, row)
            if units:
                rows.extend((row, unit, index == 0) for index, unit in enumerate(units))
            else:
                unscoped += 1
        if not rows:
            return 0, unscoped
        inputs = await self._aggregates.prepare(conn, table, rows)
        updated, copies, sources = [], [], []
        for index, (row, unit, first) in enumerate(rows):
            planes = await self._aggregates.values(conn, table, row, unit, batch=inputs, slot=index)
            if first and table is not PRESENCE_PLACES:
                updated.append({**planes, **{f"_source_{key}": row[key] for key in keys}})
            else:
                copy = {**row, **planes}
                copy.pop("id", None)
                copies.append(copy)
                sources.append(row)
        await _register_keys(conn, table, (*updated, *copies))
        if copies:
            await _number_copies(conn, table, copies)
            await _hold_copies_as_sources(conn, table, sources, copies)
        if table is PRESENCE_PLACES:
            await conn.execute(PRESENCE_PLACES.delete().where(
                PRESENCE_PLACES.c.unit.is_(None),
                sa.tuple_(*(PRESENCE_PLACES.c[name] for name in keys)).in_({
                    tuple(row[name] for name in keys) for row, _, _ in rows
                }),
            ))
        if updated:
            # A linked place/corridor can be NULL on some source rows.
            links = {"place_id", "corridor_id"} & set(table.c.keys())
            originals = (row for row, _, first in rows if first)
            for values, source in zip(updated, originals, strict=True):
                for key in links:
                    values.setdefault(key, source[key])
            await _update_rows(conn, table, keys, updated)
        if copies:
            await _insert_copies(conn, table, copies)
            await _relink_children(conn, table, sources, copies)
        return len(rows), unscoped

    async def place_source_readings(self, *, batch_size: int) -> TableRegistration:
        """Place each reading stored before units were recorded. A reading stays one row."""
        h = SOURCE_HEALTH.c
        stmt = sa.select(h.id, h.source, h.scope).where(
            h.units.is_(None), ~h.revoked,
        ).order_by(h.id).limit(batch_size).with_for_update()
        admitted: dict[tuple[str, str], tuple[str, ...]] = {}
        cursor = placed = unscoped = seen = 0
        self._progress("source_health", seen)
        while True:
            if self._before_batch is not None:
                await self._before_batch()
            async with self._engine.begin() as conn:
                rows = (await conn.execute(stmt.where(h.id > cursor))).all()
                if not rows:
                    return TableRegistration(placed, unscoped)
                seen = self._advance("source_health", seen, len(rows))
                cursor = rows[-1].id
                page: dict[tuple[str, ...], list[int]] = defaultdict(list)
                for row in rows:
                    key = row.source, row.scope
                    if key not in admitted:
                        admitted[key] = tuple(sorted(set(await self._scope.health_units(*key))))
                    page[admitted[key]].append(row.id)
                unscoped += len(page.pop((), []))
                for units, ids in page.items():
                    await conn.execute(sa.update(SOURCE_HEALTH).where(
                        h.id.in_(ids)).values(units=list(units)))
                    placed += len(ids)

    async def backfill_presence_fix_units(self, *, batch_size: int) -> TableRegistration:
        """Assign raw fixes to their observing units in the source transaction."""
        table = PRESENCE_FIXES
        stmt = (
            sa.select(table).where(table.c.unit.is_(None))
            .order_by(table.c.id).limit(batch_size).with_for_update()
        )
        cursor = None
        registered = unscoped = covered = seen = 0
        memberships: dict[str, tuple[str, ...]] = {}
        self._progress("presence_fixes", seen)
        while True:
            if self._before_batch is not None:
                await self._before_batch()
            async with self._engine.begin() as conn:
                page = stmt if cursor is None else stmt.where(table.c.id > cursor)
                rows = (await conn.execute(
                    page.with_only_columns(table.c.id, table.c.person_id),
                )).all()
                if not rows:
                    return TableRegistration(registered, unscoped, covered)
                seen = self._advance("presence_fixes", seen, len(rows))
                cursor = rows[-1].id
                # Resolve each distinct person once, including the empty/unavailable result.
                for person in {row.person_id for row in rows} - memberships.keys():
                    memberships[person] = await self._scope.person_units(person)
                n, outside, existing = await _place_fixes(
                    conn, page.where(table.c.id <= cursor), memberships,
                )
                registered += n
                unscoped += outside
                covered += existing

    def _advance(self, step: str, seen: int, rows: int) -> int:
        if (seen + rows) // self._progress_every > seen // self._progress_every:
            self._progress(step, seen + rows)
        return seen + rows

    async def validate_pairs(self) -> None:
        self._progress("validate_pairs", 0)
        async with self._engine.begin() as conn:
            for name in (*BACKFILL_ITEM_SOURCES, *BACKFILL_AGGREGATE_FAMILIES):
                ident = conn.dialect.identifier_preparer.quote_identifier
                check = ident(f"ck_{name}_graph_pair")
                stmt = sa.text(f"ALTER TABLE {ident(name)} VALIDATE CONSTRAINT {check}")
                await conn.execute(stmt)
