"""Synthetic cutover cohort. No fixture rows are captured from a deployment."""

from itertools import batched

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.schema import METADATA
from tests.integration.snapshot_rows import ROWS

HEALTH_ROWS = 2_340_000
REGISTRY_ROWS = 2_400_000
MESSAGE_ROWS = 29_960


async def _registered_health(conn: AsyncConnection, rows: int) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        SELECT 'health:' || n, 'cutover-' ||
            CASE WHEN n % 10 < 6 THEN 1 WHEN n % 10 < 9 THEN 2 ELSE 3 END, 'item'
          FROM generate_series(1, :rows) n
    """), {"rows": rows})
    await conn.execute(sa.text("""
        INSERT INTO source_health (
            source, scope, event, outcome, at_ms, graph_id, unit, occurred_at, asserted_at
        )
        SELECT 'presence', 'scope-' || (n % 12), 'poll', 'ok', 1760000000000+n,
            'health:' || n, 'cutover-' ||
            CASE WHEN n % 10 < 6 THEN 1 WHEN n % 10 < 9 THEN 2 ELSE 3 END,
            to_timestamp((1760000000000+n)/1000.0), to_timestamp((1760000000000+n)/1000.0)
          FROM generate_series(1, :rows) n
    """), {"rows": rows})


async def _messages(conn: AsyncConnection, count: int) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        SELECT 'message:' || n, 'cutover-' || (1+n%3), 'item' FROM generate_series(1, :n) n
    """), {"n": count})
    await conn.execute(sa.text("""
        INSERT INTO messages (
            platform, conversation_id, conversation_type, sender_id, body, ts,
            graph_id, unit, origin_room, identities, occurred_at, asserted_at
        )
        SELECT 'signal', 'generated-cutover-' || n%9, 'group', 'fixture-' || n%50,
            'generated conversation ' || n%40 || ' indexed text ' || n,
            1760000000000+n, 'message:' || n, 'cutover-' || (1+n%3),
            'generated-cutover-' || n%9, ARRAY['fixture-' || n%50],
            to_timestamp((1760000000000+n)/1000.0), to_timestamp((1760000000000+n)/1000.0)
          FROM generate_series(1, :n) n
    """), {"n": count})


async def _legacy_touches(conn: AsyncConnection) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        SELECT 'touch:' || n, m.unit, 'item'
          FROM generate_series(1, 40) n JOIN messages m ON m.id = n
    """))
    await conn.execute(sa.text("""
        INSERT INTO message_reaction (message_id, sender_id, emoji, ts, graph_id, unit)
        SELECT m.id, 'historical-sender', 'ok', m.ts+1, 'touch:' || m.id, m.unit
          FROM messages m WHERE m.id BETWEEN 1 AND 20
    """))
    await conn.execute(sa.text("""
        INSERT INTO message_delete (message_id, sender_id, ts, graph_id, unit)
        SELECT m.id, 'historical-sender', m.ts+2, 'touch:' || m.id, m.unit
          FROM messages m WHERE m.id BETWEEN 21 AND 40
    """))


async def _kind_rows(conn: AsyncConnection, name: str, count: int) -> None:
    table = METADATA.tables[name]
    registry = METADATA.tables["registry"]
    for batch in batched(range(count), 500):
        rows = [{**ROWS[name](n), "unit": "cutover-1"} for n in batch]
        await conn.execute(sa.insert(registry), [
            {"id": row["id"], "unit": row["unit"], "kind": name} for row in rows
        ])
        await conn.execute(sa.insert(table), rows)


async def _aggregates(conn: AsyncConnection, count: int) -> None:
    await conn.execute(sa.insert(METADATA.tables["rollup_build"]).values(ROWS["rollup_build"](0)))
    registry = METADATA.tables["registry"]
    for batch in batched(range(count), 500):
        rows = []
        for n in batch:
            sample = ROWS["rollup_tie"](n)
            rows.append({**sample, "build_id": ROWS["rollup_build"](0)["id"],
                         "graph_id": f"aggregate:{n}", "unit": "cutover-1"})
        await conn.execute(sa.insert(registry), [
            {"id": row["graph_id"], "unit": row["unit"], "kind": "aggregate"} for row in rows
        ])
        await conn.execute(sa.insert(METADATA.tables["rollup_tie"]), rows)


async def populate_cutover_fixture(conn: AsyncConnection) -> None:
    """A skewed 2.4M-row registry, with matching held source rows and history."""
    await _registered_health(conn, HEALTH_ROWS)
    await _messages(conn, MESSAGE_ROWS)
    await _legacy_touches(conn)
    await _kind_rows(conn, "claim", 5_000)
    await _kind_rows(conn, "entity", 5_000)
    await _aggregates(conn, 20_000)
    await conn.execute(sa.text("""
        INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
        SELECT 'cutover-' || (1 + n % 3), 'initial:' || n, clock_timestamp(),
               jsonb_build_object('message:' || n, 'messages')
          FROM generate_series(1, 2000) n
    """))
    await conn.execute(sa.text("""
        UPDATE claim SET state = 'retired'
         WHERE id IN (SELECT id FROM claim ORDER BY id LIMIT 500)
    """))
    await conn.execute(sa.text("""
        UPDATE graph_search
           SET embedding = (ARRAY[1::real] || array_fill(0::real, ARRAY[2047]))::halfvec(2048),
               embedding_model = 'generated', embedded_at = 1760000000000,
               embed_attempts = 1, embed_error = 'fixture', embed_input = 'text'
         WHERE graph_id IN (SELECT graph_id FROM graph_search ORDER BY graph_id LIMIT 500)
    """))
