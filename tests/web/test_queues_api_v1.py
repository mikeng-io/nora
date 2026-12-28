"""Web tests for the `system` `queues` collection on Nora's private v1 door."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from nora.app.api import build_private_door, private_routes
from nora.app.bridge_queue import BridgeRuntime, StreamReader
from nora.app.queues_api import queues_route
from nora.obs.metrics import Metrics
from nora.platform.bridge.inspection import QueueInspection, QueueInspector, StreamSnapshot
from nora.platform.registry import AdapterRegistry

TOKEN = "synthetic-operator-token-queues"  # noqa: S105 — synthetic test fixture
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
ACCOUNT = "synthetic-account-handle"
LIST = "/v1/system/queues"


class _DeadRedis:
    async def time(self) -> Any:
        raise ConnectionError("synthetic-redis-down")


class _FixedInspector:
    """Answers each platform with the reading it was given."""

    def __init__(self, readings: dict[str, QueueInspection]) -> None:
        self.readings = readings

    async def inspect(self, streams: Any, *, platform: str = "") -> QueueInspection:
        return self.readings[platform]


def _reading(
    *, waiting: int | None = 0, db_status: str = "ok", error: str | None = None,
    truncated: bool = False, coherent: bool = True,
) -> QueueInspection:
    """A reading as the inspector builds it: a degraded one keeps empty mappings."""
    stream = StreamSnapshot(
        stream=f"nq:in:x:{ACCOUNT}", waiting=None if error else waiting,
        waiting_oldest_ms=1500 if waiting and not error else None,
        pending=None if error else 0, truncated=truncated, error=error, coherent=coherent,
    )
    return QueueInspection(
        status=(
            "ok" if coherent and not (error or truncated) and db_status == "ok"
            else "unavailable"
        ),
        platform="x", db_status=db_status, streams=(stream,),
        deferred={"pending": 2} if db_status == "ok" else {},
        uncertain_actions=0 if db_status == "ok" else None,
    )


def _runtime(inspector: Any, *platforms: str) -> BridgeRuntime:
    readers = [
        StreamReader(platform=p, account_key=ACCOUNT, redis=None, store=None)
        for p in platforms
    ]
    return BridgeRuntime(
        redis=None, store=None, readers=readers, runner=None, inspector=inspector,
    )


async def _client(aiohttp_client: Any, runtime: BridgeRuntime) -> Any:
    app = build_private_door(
        routes=(queues_route(runtime=runtime),), metrics=Metrics(), token=TOKEN,
    )
    return await aiohttp_client(app)


async def _read(client: Any, path: str = LIST) -> tuple[int, dict[str, Any]]:
    response = await client.get(path, headers=HEADERS)
    body = await response.json()
    assert ACCOUNT not in json.dumps(body)
    return response.status, body


async def test_no_credential_is_refused(aiohttp_client: Any) -> None:
    client = await _client(aiohttp_client, _runtime(_FixedInspector({"signal": _reading()}),
                                                    "signal"))

    for headers in ({}, {"Authorization": "Bearer wrong"}):
        for path in (LIST, f"{LIST}/signal"):
            response = await client.get(path, headers=headers)
            assert response.status == 401, (path, headers)
            assert await response.json() == {"error": "unauthorized"}


async def test_an_unmeasured_section_is_unavailable_and_never_reads_as_empty(
    aiohttp_client: Any,
) -> None:
    inspector = _FixedInspector({
        "signal": _reading(waiting=3, db_status="unavailable"),
        "discord": _reading(error="ConnectionError"),
        "whatsapp": _reading(truncated=True, db_status="skipped"),
        "telegram": _reading(waiting=4, coherent=False),
    })
    client = await _client(
        aiohttp_client, _runtime(inspector, "signal", "discord", "whatsapp", "telegram"),
    )

    status, body = await _read(client)

    assert (status, body["outcome"], body["from"]["complete"]) == (200, "ok", False)
    assert body["from"]["failed"] == [
        "bridge.queues.discord.inbound", "bridge.queues.signal.work",
        "bridge.queues.telegram.inbound",
        "bridge.queues.whatsapp.inbound", "bridge.queues.whatsapp.work",
    ]
    items = {item["id"]: item for item in body["payload"]["items"]}
    unmeasured_work = {
        "state": "unavailable", "deferred": None, "retained": None,
        "uncertain_actions": None, "oldest_due_seconds": None,
    }
    unmeasured_inbound = {
        "state": "unavailable", "waiting": None, "waiting_oldest_seconds": None,
        "pending": None, "pending_oldest_seconds": None,
    }
    assert items["signal"]["work"] == unmeasured_work
    assert (items["signal"]["inbound"]["waiting"],
            items["signal"]["inbound"]["waiting_oldest_seconds"]) == (3, 1.5)
    assert items["discord"]["inbound"] == unmeasured_inbound
    assert items["discord"]["work"]["deferred"] == {"pending": 2}
    assert items["telegram"]["inbound"] == unmeasured_inbound
    assert items["whatsapp"] == {
        "id": "whatsapp", "inbound": unmeasured_inbound, "work": unmeasured_work,
    }
    one_status, one = await _read(client, f"{LIST}/whatsapp")
    assert (one_status, one["outcome"], one["payload"]) == (503, "unavailable", None)


async def test_a_measured_zero_is_ok_and_an_unknown_platform_is_nothing_found(
    aiohttp_client: Any,
) -> None:
    client = await _client(
        aiohttp_client, _runtime(_FixedInspector({"signal": _reading()}), "signal"),
    )

    _, body = await _read(client)
    assert body["from"]["complete"] is True
    assert body["payload"]["items"][0]["inbound"]["waiting"] == 0
    _, one = await _read(client, f"{LIST}/signal")
    assert (one["outcome"], one["payload"]["work"]["state"]) == ("ok", "ok")
    _, missing = await _read(client, f"{LIST}/instagram")
    assert (missing["outcome"], missing["payload"]) == ("nothing_found", None)


@pytest.mark.parametrize("wiring", ["no-inspector", "dead-redis"])
async def test_nothing_measured_at_all_is_unavailable(aiohttp_client: Any, wiring: str) -> None:
    runtime = {
        "no-inspector": _runtime(None, "signal"),
        "dead-redis": _runtime(QueueInspector(_DeadRedis()), "signal"),
    }[wiring]
    client = await _client(aiohttp_client, runtime)

    for path in (LIST, f"{LIST}/signal"):
        status, body = await _read(client, path)
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None), path


async def test_the_private_door_serves_queues_only_where_bridges_run(
    aiohttp_client: Any,
) -> None:
    runtime = _runtime(None, "signal")
    for wired, status in (({}, 404), ({"bridge_runtime": None}, 404),
                          ({"bridge_runtime": runtime}, 503)):
        deps = SimpleNamespace(
            registry=AdapterRegistry(adapters={}, identities={}),
            record_store=None, doctrine_store=None, **wired,
        )
        client = await aiohttp_client(build_private_door(
            routes=private_routes(deps), metrics=Metrics(), token=TOKEN,
        ))
        assert (await client.get(LIST, headers=HEADERS)).status == status
        contract = await client.get("/v1/contract", headers=HEADERS)
        assert contract.status == 200
        assert (LIST in json.dumps(await contract.json())) is (status == 503)
