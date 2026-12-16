"""Measure the graph cutover from populated native tables."""

import asyncio
from time import monotonic

import pytest
import sqlalchemy as sa
from alembic import command
from testcontainers.postgres import PostgresContainer

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import alembic_config, prepare_graph_query_schema
from scripts.ci_images import image_for_ci
from tests.conftest import PG_IMAGE
from tests.fixtures.graph_query_provenance import graph_query_provenance as graph_query_provenance
from tests.fixtures.graph_query_shapes import HEALTH_ROWS, MESSAGE_ROWS, populate_cutover_fixture

pytestmark = pytest.mark.usefixtures("graph_query_provenance")


@pytest.fixture(scope="session")
def _pg_container():
    # The history backfill and its indexes outgrow the shared fixture's 2 GiB tmpfs.
    with PostgresContainer(image_for_ci(PG_IMAGE), driver="psycopg") as pg:
        yield pg


async def _compatible_insert(conn, sequence):
    # Strides spread inserts across the existing health and message ID ranges.
    health_slot = 1 + (sequence * 1_002_023) % HEALTH_ROWS
    message_slot = 1 + (sequence * 9_973) % MESSAGE_ROWS
    health_residue = health_slot % 10
    health_unit = 1 if health_residue < 6 else 2 if health_residue < 9 else 3
    key = {
        "receipt": f"writer:{sequence}", "stamp": 1760100000000 + sequence,
        "health": f"health:{health_slot}:concurrent:{sequence}",
        "health_unit": f"cutover-{health_unit}",
        "message": f"message:{message_slot}:concurrent:{sequence}",
        "message_unit": f"cutover-{1 + message_slot % 3}",
        "claim": f"claim:{message_slot}:concurrent:{sequence}",
    }
    statements = (
        ("registry", """
            INSERT INTO registry (id, unit, kind)
            VALUES (:health, :health_unit, 'item'), (:message, :message_unit, 'item'),
                   (:claim, :message_unit, 'claim')
        """),
        ("source_health", """
            INSERT INTO source_health (source, scope, event, outcome, at_ms, graph_id, unit)
            VALUES ('presence', 'concurrent', 'poll', 'ok', :stamp, :health, :health_unit)
        """),
        ("messages", """
            INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, body,
                                  ts, graph_id, unit, occurred_at)
            VALUES ('signal', 'concurrent', 'group', 'fixture-sender', 'concurrent message', :stamp,
                    :message, :message_unit, clock_timestamp())
        """),
        ("claim", """
            INSERT INTO claim (id, unit, kind, basis, state, writer, reasoning, confidence,
                               part, exposure, content, identities)
            VALUES (:claim, :message_unit, 'claim', 'inferred', 'live', 'cutover-writer',
                    'told', 'low', 'fact', 'internal', '{"text":"concurrent claim"}',
                    ARRAY['fixture-author'])
        """),
        ("legacy_message_search", """
            DELETE FROM graph_search WHERE graph_id = :message AND unit = :message_unit
        """),
        ("graph_replay_receipt", """
            INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
            VALUES (:message_unit, :receipt, clock_timestamp(),
                    jsonb_build_object(CAST(:message AS text), 'messages'))
        """),
    )
    for _, statement in statements:
        await conn.execute(sa.text(statement), key)


async def _write_claim_while_preparing(conn, sequence):
    graph_id = f"cutover-claim-writer:{sequence}"
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind, table_name)
        VALUES (:id, 'cutover-1', 'claim', 'claim')
    """), {"id": graph_id})
    await conn.execute(sa.text("""
        INSERT INTO claim (id, unit, kind, basis, state, writer, reasoning, confidence, part,
                           exposure, content)
        VALUES (:id, 'cutover-1', 'claim', 'inferred', 'hidden', 'cutover-writer', 'told',
                'low', 'fact', 'internal', '{"text":"generated cutover writer"}')
    """), {"id": graph_id})


async def test_graph_query_cutover_budget(empty_pg_url, record_property):
    """Time the supported registry upgrade with the native health and message cohort."""
    await asyncio.to_thread(command.upgrade, alembic_config(empty_pg_url), "0164_resource_registry")
    engine = create_sql_engine(empty_pg_url)
    try:
        async with engine.begin() as conn:
            await populate_cutover_fixture(conn)
        started = monotonic()
        await asyncio.to_thread(prepare_graph_query_schema, empty_pg_url, reader_indexes=True)
        elapsed = monotonic() - started
        record_property("graph_query_cutover_seconds", elapsed)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text("""
                SELECT count(*) FROM row_history WHERE table_name = 'source_health'
                AND op = 'backfill'
            """)) == HEALTH_ROWS
            assert await conn.scalar(sa.text("SELECT count(*) FROM messages")) == MESSAGE_ROWS
        assert elapsed <= 300
    finally:
        await engine.dispose()
