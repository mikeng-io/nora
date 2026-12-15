"""Hide recorded reminder deliveries from a disposable eval clone before window replay.

Deleting the matched `messages` rows and every referencing row from the disposable
clone avoids `messages.hidden_at` (the revocation mechanism, which triggers
revocation overlays and aggregate revocation markers that Nora could observe).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.models import parse_mentions_json
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.schema import (
    BRIDGE_ACTION,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    ROW_HISTORY,
)
from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox_restore import harness_engine
from nora.subject.sandbox_trial import is_disposable_clone

DELIVERY_WINDOW_SECONDS = 60


@dataclass(frozen=True, slots=True)
class HiddenDeliveries:
    """Recorded reminder delivery messages removed from a disposable clone."""

    count: int
    message_ids: tuple[int, ...]
    reminder_count: int


_MATCH_DELIVERIES_SQL = sa.text("""
    SELECT r.id AS reminder_id,
           m.id, m.graph_id, m.unit, m.platform, m.conversation_id, m.ts,
           m.event_at
      FROM reminders r
      CROSS JOIN LATERAL (
          SELECT msg.id, msg.graph_id, msg.unit, msg.platform, msg.conversation_id, msg.ts,
                 COALESCE(
                     msg.occurred_at, msg.asserted_at, to_timestamp(msg.ts / 1000.0)
                 ) AS event_at
            FROM messages msg
           WHERE msg.is_nora = 1
             AND msg.platform = r.platform
             AND msg.conversation_id = r.conversation_id
             AND COALESCE(
                     msg.occurred_at, msg.asserted_at, to_timestamp(msg.ts / 1000.0)
                 ) >= r.fired_at
             AND COALESCE(
                     msg.occurred_at, msg.asserted_at, to_timestamp(msg.ts / 1000.0)
                 ) <= r.fired_at + make_interval(secs => :window_seconds)
           ORDER BY COALESCE(
                        msg.occurred_at, msg.asserted_at, to_timestamp(msg.ts / 1000.0)
                    ), msg.id
           LIMIT 1
      ) m
     WHERE r.outcome = 'sent' AND r.fired_at IS NOT NULL
     ORDER BY m.id, r.id
""")


def _in_any_window(
    at: datetime, windows: Sequence[tuple[datetime, datetime | None]] | None,
) -> bool:
    if windows is None:
        return True
    return any(at > since and (until is None or at <= until) for since, until in windows)


async def _find_recorded_deliveries(
    conn: AsyncConnection,
    *,
    keep: frozenset[int] = frozenset(),
    windows: Sequence[tuple[datetime, datetime | None]] | None,
) -> tuple[list[dict[str, Any]], int]:
    if windows is not None and not windows:
        return [], 0
    matched = (await conn.execute(
        _MATCH_DELIVERIES_SQL, {"window_seconds": DELIVERY_WINDOW_SECONDS},
    )).mappings().all()
    by_message: dict[int, dict[str, Any]] = {}
    reminders: set[Any] = set()
    kept: set[int] = set()
    for row in matched:
        if not _in_any_window(row["event_at"], windows):
            continue
        if row["id"] in keep:
            kept.add(row["id"])
            continue
        reminders.add(row["reminder_id"])
        msg_id = int(row["id"])
        if msg_id not in by_message:
            by_message[msg_id] = {
                "id": msg_id,
                "graph_id": row["graph_id"],
                "unit": row["unit"],
                "platform": row["platform"],
                "conversation_id": row["conversation_id"],
                "ts": int(row["ts"]),
            }
    if keep != kept:
        raise EvidenceError("requested delivery not found in replay windows")
    return [by_message[mid] for mid in sorted(by_message)], len(reminders)


async def _collect_child_keys(
    conn: AsyncConnection, msg_ids: list[int],
) -> tuple[set[tuple[str, str]], dict[str, list[Any]]]:
    graph_keys: set[tuple[str, str]] = set()
    native_keys: dict[str, list[Any]] = {}
    for table in (MESSAGE_EDIT, MESSAGE_REACTION, MESSAGE_DELETE):
        rows = (await conn.execute(sa.select(
            table.c.id, table.c.unit, table.c.graph_id,
        ).where(table.c.message_id.in_(msg_ids)))).all()
        if rows:
            native_keys[table.name] = [int(r.id) for r in rows]
            graph_keys.update((str(r.unit), str(r.graph_id)) for r in rows if r.unit and r.graph_id)
    media_rows = (await conn.execute(sa.select(
        MEDIA_ITEM.c.message_id, MEDIA_ITEM.c.sha256, MEDIA_ITEM.c.unit, MEDIA_ITEM.c.graph_id,
    ).where(MEDIA_ITEM.c.message_id.in_(msg_ids)))).all()
    if media_rows:
        native_keys[MEDIA_ITEM.name] = [(int(r.message_id), str(r.sha256)) for r in media_rows]
        graph_keys.update(
            (str(r.unit), str(r.graph_id)) for r in media_rows if r.unit and r.graph_id
        )
    return graph_keys, native_keys


async def _delete_graph_keys(
    conn: AsyncConnection,
    dead_nodes: set[tuple[str, str]],
    tombstoned_exchanges: set[tuple[str, str]],
) -> None:
    if tombstoned_exchanges:
        await conn.execute(sa.delete(GRAPH_EXCHANGE).where(
            sa.tuple_(GRAPH_EXCHANGE.c.unit, GRAPH_EXCHANGE.c.graph_id).in_(tombstoned_exchanges),
        ))
    deleted_edges = set((await conn.execute(
        sa.delete(EDGE).where(sa.or_(
            sa.tuple_(EDGE.c.unit, EDGE.c.src_id).in_(dead_nodes),
            sa.tuple_(EDGE.c.unit, EDGE.c.dst_id).in_(dead_nodes),
            sa.tuple_(EDGE.c.unit, EDGE.c.id).in_(dead_nodes),
        )).returning(EDGE.c.unit, EDGE.c.id),
    )).all())
    dead_registry = dead_nodes | {(str(u), str(gid)) for u, gid in deleted_edges}
    await conn.execute(sa.delete(GRAPH_STIMULUS_CLAIM).where(
        sa.tuple_(GRAPH_STIMULUS_CLAIM.c.unit, GRAPH_STIMULUS_CLAIM.c.graph_id).in_(dead_registry),
    ))
    await conn.execute(sa.delete(GRAPH_STIMULUS).where(sa.or_(
        sa.tuple_(GRAPH_STIMULUS.c.unit, GRAPH_STIMULUS.c.graph_id).in_(dead_registry),
        sa.tuple_(GRAPH_STIMULUS.c.unit, GRAPH_STIMULUS.c.revision_id).in_(dead_registry),
    )))
    for table in (GRAPH_SEARCH, GRAPH_REPLAY_READY_INPUT):
        await conn.execute(sa.delete(table).where(
            sa.tuple_(table.c.unit, table.c.graph_id).in_(dead_registry),
        ))
    await conn.execute(sa.delete(REGISTRY).where(
        sa.tuple_(REGISTRY.c.unit, REGISTRY.c.id).in_(dead_registry),
    ))
    h = ROW_HISTORY.c
    await conn.execute(sa.delete(ROW_HISTORY).where(
        h.table_name.in_(("registry", "edge")),
        sa.tuple_(h.row_key["unit"].astext, h.row_key["id"].astext).in_(dead_registry),
    ))
    if tombstoned_exchanges:
        await conn.execute(sa.delete(ROW_HISTORY).where(
            h.table_name == "graph_exchange",
            sa.tuple_(h.row_key["unit"].astext, h.row_key["graph_id"].astext).in_(
                tombstoned_exchanges,
            ),
        ))


async def _delete_deliveries_in(
    conn: AsyncConnection, rows: list[dict[str, Any]],
) -> None:
    await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
    msg_ids = [int(row["id"]) for row in rows]
    msg_graph_keys = {
        (str(row["unit"]), str(row["graph_id"]))
        for row in rows if row["unit"] and row["graph_id"]
    }
    child_graph_keys, child_native_keys = await _collect_child_keys(conn, msg_ids)

    affected_exchanges: set[tuple[str, str]] = set()
    if msg_graph_keys:
        exch_rows = (await conn.execute(sa.text("""
            SELECT DISTINCT g.unit, g.graph_id
              FROM graph_exchange g
              JOIN unnest(CAST(:units AS text[]), CAST(:gids AS text[])) AS target(unit, gid)
                ON g.unit = target.unit AND target.gid = ANY(g.members)
             WHERE g.state = 'live'
        """), {
            "units": [u for u, _ in msg_graph_keys],
            "gids": [g for _, g in msg_graph_keys],
        })).all()
        affected_exchanges = {(str(r.unit), str(r.graph_id)) for r in exch_rows}

    await conn.execute(sa.delete(BRIDGE_ACTION).where(BRIDGE_ACTION.c.message_id.in_(msg_ids)))
    await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id.in_(msg_ids)))

    h = ROW_HISTORY.c
    await conn.execute(sa.delete(ROW_HISTORY).where(
        h.table_name == "messages",
        sa.cast(h.row_key["id"].astext, sa.Integer).in_(msg_ids),
    ))
    for table_name, ids in child_native_keys.items():
        if table_name == MEDIA_ITEM.name:
            await conn.execute(sa.delete(ROW_HISTORY).where(
                h.table_name == MEDIA_ITEM.name,
                sa.tuple_(
                    sa.cast(h.row_key["message_id"].astext, sa.Integer),
                    h.row_key["sha256"].astext,
                ).in_(ids),
            ))
        else:
            await conn.execute(sa.delete(ROW_HISTORY).where(
                h.table_name == table_name,
                sa.cast(h.row_key["id"].astext, sa.Integer).in_(ids),
            ))

    if msg_graph_keys:
        await SqlExchanges().refresh_removed(conn, rows)  # type: ignore[arg-type]
        tombstoned_exchanges: set[tuple[str, str]] = set()
        if affected_exchanges:
            tomb_rows = (await conn.execute(sa.select(
                GRAPH_EXCHANGE.c.unit, GRAPH_EXCHANGE.c.graph_id,
            ).where(
                sa.tuple_(GRAPH_EXCHANGE.c.unit, GRAPH_EXCHANGE.c.graph_id).in_(affected_exchanges),
                GRAPH_EXCHANGE.c.state == "tombstoned",
            ))).all()
            tombstoned_exchanges = {(str(r.unit), str(r.graph_id)) for r in tomb_rows}
        dead_nodes = msg_graph_keys | child_graph_keys | tombstoned_exchanges
        await _delete_graph_keys(conn, dead_nodes, tombstoned_exchanges)
    elif child_graph_keys:
        await _delete_graph_keys(conn, child_graph_keys, set())


async def hide_recorded_reminder_deliveries(
    engine: AsyncEngine,
    *,
    keep: frozenset[int] = frozenset(),
    windows: Sequence[tuple[datetime, datetime | None]] | None = None,
) -> HiddenDeliveries:
    """Delete recorded reminder delivery messages (and all references) in `windows`."""
    async with engine.begin() as conn:
        rows, reminder_count = await _find_recorded_deliveries(conn, windows=windows, keep=keep)
        if not rows:
            return HiddenDeliveries(count=0, message_ids=(), reminder_count=0)
        await _delete_deliveries_in(conn, rows)
    ids = tuple(int(row["id"]) for row in rows)
    return HiddenDeliveries(count=len(ids), message_ids=ids, reminder_count=reminder_count)


async def replace_called_exchange(
    database_url: str, *, platform: str, room: str, cut: datetime, request: int, reply: int,
) -> str:
    """Remove a called exchange from the trial copy and recover the addressed bridge identity."""
    if not is_disposable_clone(make_url(database_url).database or ""):
        raise EvidenceError("replacing a called exchange requires a disposable eval clone")
    engine = harness_engine(database_url)
    try:
        async with engine.begin() as conn:
            m = MESSAGES.c
            rows = (await conn.execute(sa.select(
                m.id, m.graph_id, m.unit, m.platform, m.conversation_id, m.ts, m.is_nora,
                m.sender_id, m.mentions_json, m.delivery_status,
            ).where(
                m.platform == platform, m.conversation_id == room, m.id.in_((request, reply)),
                m.ts > int(cut.timestamp() * 1000), m.state == "live", m.hidden_at.is_(None),
            ).order_by(m.ts))).mappings().all()
            if (len(rows) != 2 or rows[0]["id"] != request or rows[0]["is_nora"]
                    or not rows[1]["is_nora"] or rows[1]["delivery_status"] != "sent"
                    or rows[0]["unit"] != rows[1]["unit"] or rows[0]["ts"] >= rows[1]["ts"]):
                raise EvidenceError("expected a recorded request and its sent reply")
            handle = rows[1]["sender_id"]
            if handle not in (parse_mentions_json(rows[0]["mentions_json"]) or ()):
                raise EvidenceError("recorded request did not mention the replying account")
            await _delete_deliveries_in(conn, [dict(row) for row in rows])
            return handle
    finally:
        await engine.dispose()


async def hide_clone_recorded_reminder_deliveries(
    database_url: str,
    *,
    keep: frozenset[int] = frozenset(),
    windows: Sequence[tuple[datetime, datetime | None]] | None = None,
) -> HiddenDeliveries:
    """Delete recorded reminder deliveries from a disposable eval clone database."""
    name = make_url(database_url).database or ""
    if not is_disposable_clone(name):
        raise EvidenceError("hiding recorded reminder deliveries requires a disposable eval clone")
    engine = harness_engine(database_url)
    try:
        return await hide_recorded_reminder_deliveries(engine, windows=windows, keep=keep)
    finally:
        await engine.dispose()
