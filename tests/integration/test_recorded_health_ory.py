"""Integration test: the public door's own process, over real Postgres and the pinned Ory stack,
serves the record of the parts its configuration switches on."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from nora.app.source_health import AdapterHealthRecorder
from nora.config import PresenceConfig
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.ports import AdapterHealth
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.metrics import Metrics
from tests.builders import override_config
from tests.integration.public_door_world import ROOM, door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]


async def test_the_door_serves_what_nora_recorded_and_less_of_it_to_who_lost_their_room(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = override_config(door_config(example_config, tmp_path, ory), {
        "presence": PresenceConfig(enabled=True, managed_circle_ids=("generated-circle",))})
    async with door_world(cfg, clean_pg_url) as world:
        engine = create_sql_engine(clean_pg_url)
        try:
            for ago in (120, 60, 1):
                await AdapterHealthRecorder(
                    log=SqlSourceHealthLog(engine), metrics=Metrics(),
                    clock=lambda ago=ago: time.time() - ago,
                ).sample(AdapterHealth("signal", connected=ago != 1, detail="socket closed"))
        finally:
            await engine.dispose()

        status, body = await world.get("/v1/system/health", headers=world.headers)
        parts = {item["id"]: item for item in body["payload"]["items"]}
        assert (status, body["scope"]) == (200, {"kind": "installation"})
        assert parts["platform.signal"]["state"] == "unavailable"
        assert parts["positions"]["state"] == "unknown"

        past = "/v1/system/health/platform.signal/interruptions"
        status, body = await world.get(past, headers=world.headers)
        assert (status, [item["state"] for item in body["payload"]["items"]]) == (
            200, ["unavailable"])
        assert body["payload"]["items"][0]["since"] == parts["platform.signal"]["since"]
        assert "socket closed" not in str(body)

        room = ResourceAddress(ResourceKind.GROUP_ROOM, "/".join(ROOM))
        managed = world.process.parts.shared.managed
        changed = await managed.statements.change(release=(Statement(
            Identity(world.person), Action.MANAGE_GRANTS, room, Effect.ALLOW, authored()),),
            operation_id="lose-the-room")
        assert changed.status.value == "complete", changed
        assert (await managed.authority.publish()).status.value == "complete"
        status, body = await world.get("/v1/system/health", headers=world.headers)
        nothing = {"reason": None, "last_event_at": None, "first_recorded_at": None}
        assert (status, body["payload"]["items"]) == (200, [
            {"id": "messages", "state": "unknown", "since": None, **nothing},
            {"id": "model", "state": "unknown", "since": None, **nothing},
            {"id": "platform.signal", "state": "unavailable",
             "since": parts["platform.signal"]["since"], **nothing},
            {"id": "positions", "state": "unknown", "since": None, **nothing}])
        status, body = await world.get(past, headers=world.headers)
        assert (status, body["outcome"], body["payload"]) == (200, "nothing_found", None)

        status, body = await world.get("/v1/system/installations", headers=world.headers)
        assert (status, body["payload"]["items"]) == (200, [
            {"id": "installation", "timezone": cfg.cognition.timezone,
             "map_seconds": cfg.presence.retention_days * 86_400, "notification_key": None,
             "uploads": None, "apps": [], "features": []}])
