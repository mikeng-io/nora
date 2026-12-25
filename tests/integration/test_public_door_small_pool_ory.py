"""Integration tests: what a request of `nora public-door` takes from its own small pool. With one
connection a request that needs a second while it holds the first would wait for itself.
Generated placeholders, real Postgres and the pinned Ory stack."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from tests.integration.public_door_world import ROOM, door_config, door_world, ory
from tests.integration.test_public_door_beside_nora_ory import beside

pytestmark = pytest.mark.integration

__all__ = ["beside", "ory"]

#: One connection, and a wait for a second one that no test outlasts.
ONE = {"pool_size": 1, "statement_timeout_seconds": 60}


async def _claims(database_url: str, claims: list[dict[str, Any]]) -> None:
    """Record claims told in the room, each with what sets it apart."""
    engine = create_sql_engine(database_url)
    try:
        for n, claim in enumerate(claims, 1):
            await SqlCognitiveGraph(engine).create(CLAIM, {
                "id": f"claim-{n}", "unit": UNIT, "kind": "claim", "basis": "inferred",
                "part": "fact", "reasoning": "told", "confidence": "high", "state": "live",
                "exposure": "external", "writer": "fixture", "origin_room": ":".join(GROUP),
                "asserted_at": datetime.now(UTC), "content": {"text": "generated claim"}, **claim})
    finally:
        await engine.dispose()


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

        await _claims(world.database_url, [{"identities": [person.person_id]}])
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


async def test_a_page_of_graph_reads_at_once_is_answered_whole_over_one_connection(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    # The wait for the connection is long, so only reads that block each other use it up.
    cfg = door_config(example_config, tmp_path, ory, pool_size=1, statement_timeout_seconds=20)
    now = datetime.now(UTC) + timedelta(hours=1)  # after every row this test writes
    unit = {"unit": UNIT}
    windows = [{**unit, "since": (now - timedelta(days=15 * (n + 1))).isoformat(),
                "until": (now - timedelta(days=15 * n)).isoformat()} for n in range(12)]
    asked = [("/v1/graph/threads", unit), ("/v1/graph/claims", unit),
             ("/v1/graph/offers", unit), *(("/v1/graph/holdings", w) for w in windows)]

    async with door_world(cfg, clean_pg_url) as world:
        # What rests on a person's post is shown by their choice, asked while it is read.
        await _claims(clean_pg_url, [{"identities": [world.person], "origin_room": ":".join(ROOM),
                                      "lineage": [["social", world.person, None]]}])
        async with asyncio.timeout(45):
            answers = await asyncio.gather(*(
                world.get(path, params=params, headers=world.headers) for path, params in asked))

    assert [(status, body["outcome"]) for status, body in answers] == [(200, "ok")] * len(asked)
    assert [len(body["payload"]["items"]) for _, body in answers] == [1, 1, 0, 1] + [0] * 11
