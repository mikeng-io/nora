"""Integration tests: what a request of `nora public-door` takes from its own small pool. With one
connection a request that needs a second while it holds the first would wait for itself.
Generated placeholders, real Postgres and the pinned Ory stack."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES, OTP_CHALLENGE
from tests.integration.door_beside_nora_world import (
    GROUP,
    UNIT,
    Beside,
    seed_person,
    until,
)
from tests.integration.public_door_world import ory
from tests.integration.test_public_door_beside_nora_ory import beside

pytestmark = pytest.mark.integration

__all__ = ["beside", "ory"]

#: One connection, and a wait for a second one that no test outlasts.
ONE = {"pool_size": 1, "statement_timeout_seconds": 60}


async def _linked_to(world: Beside, table: sa.Table, person: str) -> list[bool]:
    """For each row of `table`, oldest first, whether its graph item is linked to `person`."""
    rows = await world.rows(table)
    edges = await world.rows(EDGE, EDGE.c.type == "about",
                             EDGE.c.dst_id == pointer_id(UNIT, "identity", person))
    linked = {edge["src_id"] for edge in edges}
    return [row["graph_id"] in linked for row in sorted(rows, key=lambda row: str(row["id"]))]


async def test_a_send_a_memory_operation_and_a_redemption_each_need_one_connection(
    beside: Any, ory: Any,
) -> None:
    world = beside(**ONE)
    async with asyncio.timeout(45), world.nora() as nora, world.door() as door:
        person = await seed_person(nora.app.deps.managed_services, ory.kratos_admin)
        token = await world.sign_in(door, person)  # its redemption is the first of the three

        status, sent = await door.say(token, "Fixture?")
        assert (status, sent["outcome"]) == (200, "complete")

        engine = create_sql_engine(world.database_url)
        try:
            await SqlCognitiveGraph(engine).create(CLAIM, {
                "id": "claim-1", "unit": UNIT, "kind": "claim", "basis": "inferred",
                "part": "fact", "reasoning": "told", "confidence": "high", "state": "live",
                "exposure": "external", "writer": "fixture", "origin_room": ":".join(GROUP),
                "identities": [person.person_id], "asserted_at": datetime.now(UTC),
                "content": {"text": "generated claim"}})
        finally:
            await engine.dispose()
        status, disputed, _ = await door.call(
            "POST", "/v1/intake/operations", token=token,
            json={"id": str(uuid.uuid4()), "kind": "dispute", "unit": UNIT, "subject": "claim-1"})
        assert (status, disputed["outcome"]) == (200, "complete"), disputed

    said = await _linked_to(world, MESSAGES, person.person_id)
    assert said and any(said)
    assert await _linked_to(world, DISPUTE, person.person_id) == [True]
    lines, _ = await world.portal_rows()
    edges = await world.rows(EDGE, EDGE.c.type == "about", EDGE.c.src_id == lines[0]["graph_id"])
    assert pointer_id(UNIT, "identity", person.person_id) in {edge["dst_id"] for edge in edges}


async def test_a_code_request_that_waits_holds_no_connection_of_the_requests(
    beside: Any, ory: Any,
) -> None:
    world = beside(**ONE)
    async with world.door() as door:
        person = await seed_person(door.process.parts.shared.managed, ory.kratos_admin)
        engine = create_sql_engine(world.database_url)
        try:
            async with engine.connect() as writer, engine.connect() as watch:
                await writer.execute(sa.text(
                    "LOCK TABLE managed_identifier IN ACCESS EXCLUSIVE MODE"))
                assert (await door.ask_code(person.signal_uuid))[0] == 202

                async def _held() -> bool:
                    await watch.rollback()  # the activity view is read once per transaction
                    return bool(await watch.scalar(sa.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                        "AND datname = current_database()")))

                await until(_held)
                async with asyncio.timeout(30):  # it would wait as long as the lock is held
                    assert (await door.redeem(str(uuid.uuid4()), "123456"))[0] == 401
                await writer.rollback()
        finally:
            await engine.dispose()

        async def _recorded() -> bool:
            return bool(await world.rows(OTP_CHALLENGE))

        await until(_recorded)
