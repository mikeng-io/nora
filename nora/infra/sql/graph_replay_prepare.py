"""Backfill replay receipt membership and bootstrap per-unit ready keys."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from functools import partial
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import (
    REPLAY_INPUT_SOURCES,
    REPLAY_ITEM_STIMULI,
    EmissionPolicy,
)
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, REGISTRY, REPLAY_REGISTRY_RANGE
from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_READY_STATE,
    GRAPH_REPLAY_RECEIPT,
    GRAPH_REPLAY_RECEIPT_INPUT,
    GRAPH_REPLAY_UNKNOWN_INPUT,
)
from nora.infra.sql.item_registration import (
    DEFAULT_EMISSION_POLICY,
    emission_names,
    stimulates_graph_item,
)
from nora.infra.sql.migrations_runner import (
    OnlinePreparationBatch,
    OnlinePreparationBusyError,
    online_preparation_attempts,
)
from nora.infra.sql.schema import METADATA
from nora.memory import ITEM_SOURCES

_BATCH = 512


async def receipt_batch(
    conn: AsyncConnection, cursor: tuple[str, str] | None, *,
    unit: str | None = None, size: int = _BATCH,
) -> tuple[str, str] | None:
    receipt = GRAPH_REPLAY_RECEIPT.c
    page = sa.select(receipt.unit, receipt.pass_id, receipt.inputs)
    if unit is not None:
        page = page.where(receipt.unit == unit)
    if cursor is not None:
        page = page.where(sa.tuple_(receipt.unit, receipt.pass_id) > cursor)
    batch = (page.order_by(receipt.unit, receipt.pass_id).limit(size)
             .with_for_update(read=True).cte("receipt_page"))
    keys = sa.func.jsonb_object_keys(batch.c.inputs).column_valued(
        "graph_id", joins_implicitly=True,
    )
    written = insert(GRAPH_REPLAY_RECEIPT_INPUT).from_select(
        ("unit", "graph_id", "pass_id"), sa.select(batch.c.unit, keys, batch.c.pass_id),
    ).on_conflict_do_nothing().cte("written")
    end = (await conn.execute(sa.select(batch.c.unit, batch.c.pass_id).add_cte(written)
                              .order_by(batch.c.unit.desc(), batch.c.pass_id.desc()).limit(1)
                              )).one_or_none()
    return None if end is None else (end.unit, end.pass_id)


async def restore_receipt_inputs(conn: AsyncConnection, *, unit: str | None = None) -> None:
    cursor = await receipt_batch(conn, None, unit=unit)
    while cursor is not None:
        cursor = await receipt_batch(conn, cursor, unit=unit)


async def backfill_receipt_inputs(engine: AsyncEngine) -> int:
    cursor = None
    batches = 0
    batch = OnlinePreparationBatch("replay receipt membership")
    while True:
        async for attempt in online_preparation_attempts(batch):
            async with attempt, engine.begin() as conn:
                await conn.execute(sa.text("SET LOCAL lock_timeout = '750ms'"))
                await conn.execute(sa.text("SET LOCAL statement_timeout = '750ms'"))
                next_cursor = await receipt_batch(conn, cursor, size=batch.size)
        cursor = next_cursor
        if cursor is None:
            return batches
        batches += 1


_TOUCHES = frozenset({"message_reaction", "message_delete"})


def _recorded_role(
    source: str, row: sa.RowMapping, *, observed: bool, emission: EmissionPolicy,
) -> bool | None:
    if emission.suppresses(source, row["platform"], row["event_kind"]):
        # A stimulus an earlier policy raised does not outlive the rule that now withholds it.
        return False
    stimulates = partial(
        stimulates_graph_item, source, platform=row["platform"], event_kind=row["event_kind"],
        emission=emission,
    )
    if source not in REPLAY_INPUT_SOURCES:
        # A stimulus does not give a source a role: one that stimulates live is unknown.
        return None if observed or stimulates() else False
    if observed:
        return True
    if source in {"messages", "message_edit", "media_item"} and row["is_nora"] is not None:
        return stimulates(own=bool(row["is_nora"]))
    if source in _TOUCHES and row["own"] is not None:
        return stimulates(own=row["own"])
    if source == "nora_act_outcome":
        return stimulates(failed=row["verdict"] == "failed")
    if source == "activity_event":
        return bool(row["stimulates"]) and stimulates()
    if source == "presence_event":
        # An event the source was not proved healthy around never stimulated live.
        return bool(row["source_healthy"]) and stimulates()
    if source == "social_item":
        # Live registration raises `new_item` or `strong_cue` for every post the policy admits.
        return stimulates()
    if not stimulates():
        return False
    return None


def _own_sender(platform: Any, sender: Any) -> sa.Exists:
    # Nora's platform ids are the ones her recorded messages carry; only the boolean leaves SQL.
    nora = METADATA.tables["messages"].alias("nora").c
    return sa.exists().where(
        nora.is_nora == 1, nora.platform == platform, nora.sender_id == sender,
    )


async def _source_rows(
    conn: AsyncConnection, unit: str, source: str, ids: Sequence[str],
) -> list[sa.RowMapping]:
    table = METADATA.tables[source]
    c = table.c
    event_time = sa.func.coalesce(c.occurred_at, c.asserted_at)
    query = sa.select(
        c.graph_id, event_time.label("event_time"),
        (c.state == "live").label("live"), (c.exposure != "operator").label("allowed"),
        sa.func.nora_graph_revoked(unit, c.graph_id).label("revoked"),
    )
    # The room bounds an unprovable input to a replay slice.
    query = query.add_columns(c.origin_room, *emission_names(table))
    if source == "messages":
        query = query.add_columns(c.is_nora)
    elif source in {"message_edit", "media_item", *_TOUCHES}:
        # Live registration judges a touch without its parent's visibility, so replay does too.
        parent = METADATA.tables["messages"].c
        query = query.outerjoin(
            METADATA.tables["messages"], (parent.id == c.message_id) & (parent.unit == c.unit),
        )
        if source in _TOUCHES:
            own = _own_sender(parent.platform, c.sender_id)
            query = query.add_columns(sa.case((parent.id.is_not(None), own)).label("own"))
        else:
            query = query.add_columns(parent.is_nora)
    elif source == "nora_act_outcome":
        query = query.add_columns(c.verdict)
    elif source == "activity_event":
        query = query.add_columns(c.stimulates)
    elif source == "presence_event":
        query = query.add_columns(c.source_healthy)
    result = await conn.execute(query.where(c.unit == unit, c.graph_id.in_(ids)))
    return list(result.mappings())


def _unknown(unit: str, graph_id: str, source: str, row: Any = None) -> dict[str, Any]:
    return {
        "unit": unit, "graph_id": graph_id, "source": source,
        "event_time": None if row is None else row["event_time"],
        "origin_room": None if row is None else row["origin_room"],
    }


async def _ready_page(
    conn: AsyncConnection, unit: str, candidates: Sequence[sa.Row[Any, Any]],
    emission: EmissionPolicy,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_source: dict[str, list[str]] = defaultdict(list)
    unknown: list[dict[str, Any]] = []
    for graph_id, source in candidates:
        if source not in ITEM_SOURCES:
            unknown.append(_unknown(unit, graph_id, source or "unrouted"))
        else:
            by_source[source].append(graph_id)
    ids = [gid for group in by_source.values() for gid in group]
    s = GRAPH_STIMULUS.c
    observed = set(await conn.scalars(sa.select(s.graph_id).where(
        s.unit == unit, s.kind.in_(REPLAY_ITEM_STIMULI), s.graph_id.in_(ids),
    ))) if ids else set()
    rows = []
    for source, group in by_source.items():
        source_rows = await _source_rows(conn, unit, source, group)
        found = {row["graph_id"] for row in source_rows}
        unknown.extend(_unknown(unit, gid, source) for gid in group if gid not in found)
        for row in source_rows:
            if not row["live"] or row["revoked"]:
                continue
            eligible = _recorded_role(
                source, row, observed=row["graph_id"] in observed, emission=emission,
            )
            if eligible is None or (eligible and row["event_time"] is None):
                unknown.append(_unknown(unit, row["graph_id"], source, row))
            elif eligible:
                rows.append({
                    "unit": unit, "graph_id": row["graph_id"], "event_time": row["event_time"],
                    "source": source,
                })
    return rows, unknown


async def _ready_unit(
    conn: AsyncConnection, unit: str, emission: EmissionPolicy,
) -> dict[str, int]:
    await conn.execute(sa.delete(GRAPH_REPLAY_READY_INPUT).where(
        GRAPH_REPLAY_READY_INPUT.c.unit == unit,
    ))
    # A source copied before graph cutover can lack the unknown-input table.
    keeps_unknowns = await conn.scalar(sa.text(
        "SELECT to_regclass('graph_replay_unknown_input') IS NOT NULL",
    ))
    if keeps_unknowns:
        await conn.execute(sa.delete(GRAPH_REPLAY_UNKNOWN_INPUT).where(
            GRAPH_REPLAY_UNKNOWN_INPUT.c.unit == unit,
        ))
    r = REGISTRY.c
    m = GRAPH_REPLAY_RECEIPT_INPUT.c
    statement = sa.select(r.id, r.table_name).where(
        r.unit == unit, REPLAY_REGISTRY_RANGE,
        ~sa.exists().where(m.unit == unit, m.graph_id == r.id),
    ).order_by(r.id).limit(_BATCH)
    cursor = None
    unavailable: Counter[str] = Counter()
    while True:
        page = (await conn.execute(
            statement if cursor is None else statement.where(r.id > cursor),
        )).all()
        if not page:
            break
        cursor = page[-1].id
        rows, unknown = await _ready_page(conn, unit, page, emission)
        unavailable.update(row["source"] for row in unknown)
        if rows:
            await conn.execute(sa.insert(GRAPH_REPLAY_READY_INPUT), rows)
        if unknown and keeps_unknowns:
            await conn.execute(sa.insert(GRAPH_REPLAY_UNKNOWN_INPUT), unknown)
    state = insert(GRAPH_REPLAY_READY_STATE).values(
        unit=unit, as_of=sa.func.transaction_timestamp(), unavailable_inputs=unavailable,
    )
    await conn.execute(state.on_conflict_do_update(
        index_elements=["unit"], set_={
            "as_of": state.excluded.as_of,
            "unavailable_inputs": state.excluded.unavailable_inputs,
        },
    ))
    return dict(unavailable)


async def bootstrap_ready(
    engine: AsyncEngine, emission: EmissionPolicy = DEFAULT_EMISSION_POLICY,
) -> dict[str, dict[str, int]]:
    """Build one projection per unit without holding the replay writer lock during the scan.

    `emission` is the deployment's configured policy, so an event it only records is no input.
    """
    async with engine.connect() as raw:
        conn = await raw.execution_options(isolation_level="REPEATABLE READ")
        async with conn.begin():
            units = tuple(await conn.scalars(sa.select(REGISTRY.c.unit).distinct()))
        results = {}
        for unit in sorted(units):
            key = sa.func.hashtextextended(f"graph-replay:{unit}", 0)
            rebuild_key = sa.func.hashtextextended(f"graph-ready-bootstrap:{unit}", 0)
            async for attempt in online_preparation_attempts(f"replay ready {unit}"):
                async with attempt, engine.begin() as rebuild:
                    if not await rebuild.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(
                        rebuild_key,
                    ))):
                        raise OnlinePreparationBusyError
                    async with conn.begin():
                        await conn.execute(sa.text("SET LOCAL lock_timeout = '750ms'"))
                        async with engine.begin() as admission:
                            acquire = sa.select(sa.func.pg_try_advisory_xact_lock(key))
                            if not await admission.scalar(acquire):
                                raise OnlinePreparationBusyError
                            # Take the stable snapshot before releasing admission.
                            await conn.execute(sa.select(sa.func.pg_current_snapshot()))
                        result = await _ready_unit(conn, unit, emission)
            results[unit] = result
        return results
