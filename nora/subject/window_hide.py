"""Hide recorded deliveries from a disposable eval clone before window replay.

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
from sqlalchemy.ext.asyncio import AsyncConnection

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

_NAMED_DELIVERIES_SQL = sa.text("""
    SELECT m.id, m.graph_id, m.unit, m.platform, m.conversation_id, m.ts
      FROM messages m
      CROSS JOIN (
          SELECT unit FROM messages
           WHERE platform = :platform AND conversation_id = :room AND unit IS NOT NULL
           ORDER BY id DESC LIMIT 1
      ) home
     WHERE m.id = ANY(:asked)
       AND m.is_nora = 1 AND m.delivery_status = 'sent' AND m.hidden_at IS NULL
       AND COALESCE(m.unit, home.unit) = home.unit
       AND COALESCE(m.occurred_at, m.asserted_at, to_timestamp(m.ts / 1000.0)) > :since
       AND COALESCE(m.occurred_at, m.asserted_at, to_timestamp(m.ts / 1000.0))
           <= COALESCE(:until, 'infinity'::timestamptz)
     ORDER BY m.id
""").bindparams(sa.bindparam("asked", type_=sa.ARRAY(sa.Integer)),
                sa.bindparam("since", type_=sa.DateTime(timezone=True)),
                sa.bindparam("until", type_=sa.DateTime(timezone=True)))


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
    dead_registry, gone = set(dead_nodes), dead_nodes
    while gone:  # A link may start or end at a link, and goes with it.
        gone = {(str(u), str(gid)) for u, gid in (await conn.execute(
            sa.delete(EDGE).where(sa.or_(
                sa.tuple_(EDGE.c.unit, EDGE.c.src_id).in_(gone),
                sa.tuple_(EDGE.c.unit, EDGE.c.dst_id).in_(gone),
                sa.tuple_(EDGE.c.unit, EDGE.c.id).in_(gone),
            )).returning(EDGE.c.unit, EDGE.c.id),
        )).all()}
        dead_registry |= gone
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


@dataclass(frozen=True, slots=True)
class NamedDeliveries:
    """What Nora sent in one window: `hidden` before the replay, `kept` for the case to judge."""

    since: datetime
    until: datetime | None
    hidden: frozenset[int]
    kept: frozenset[int] = frozenset()


async def _find_recorded_deliveries(
    conn: AsyncConnection, named: NamedDeliveries, *, platform: str, room: str,
) -> list[dict[str, Any]]:
    """The messages to hide; an id that Nora did not send in the window and its unit is refused."""
    asked = named.hidden | named.kept
    rows = (await conn.execute(_NAMED_DELIVERIES_SQL, {
        "asked": sorted(asked), "platform": platform, "room": room,
        "since": named.since, "until": named.until,
    })).mappings().all()
    if wrong := asked - {row["id"] for row in rows}:
        raise EvidenceError(
            f"not messages Nora sent in the window, in its unit: {sorted(wrong)}")
    return [dict(row) for row in rows if row["id"] in named.hidden]


async def hide_clone_recorded_deliveries(
    database_url: str, windows: Sequence[NamedDeliveries], *, platform: str, room: str,
) -> None:
    """Delete recorded messages of Nora's, with all that refers to them, from a disposable clone."""
    if not is_disposable_clone(make_url(database_url).database or ""):
        raise EvidenceError("hiding recorded deliveries requires a disposable eval clone")
    engine = harness_engine(database_url)
    try:
        async with engine.begin() as conn:
            rows = {row["id"]: row for named in windows if named.hidden or named.kept
                    for row in await _find_recorded_deliveries(
                        conn, named, platform=platform, room=room)}
            if rows:
                await _delete_deliveries_in(conn, list(rows.values()))
    finally:
        await engine.dispose()
