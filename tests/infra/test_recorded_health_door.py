"""The public door's `system` `health` over the record in Postgres: who is answered, with what,
and what never leaves (docs/design/web/status.md)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_routes
from nora.app.status_api import RecordedHealth
from nora.domain.access_contract import Action
from nora.domain.api import Caller, CallerKind, ContractName, ServiceRegistration
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.web.v1 import build_door
from tests.infra.test_health_history import ACTIVITY, BRIDGE, MINUTE, POSITIONS
from tests.web.test_management_reach_api import FAMILY, _allow, _h, _seeded

HEALTH = "/v1/system/health"
PAST = f"{HEALTH}/platform.signal/interruptions"
PARTS = (ACTIVITY, BRIDGE, POSITIONS)
CIRCLE, ACCOUNT, DETAIL = "c1", "generated-account-digest", "generated error text"
_MOMENT = re.compile(r'"(when|trace|until)": (?:"[^"]*"|null)')


@dataclass
class Door:
    client: Any
    world: Any
    engine: Any
    routes: Any

    async def get(self, path: str, person: str) -> tuple[int, str]:
        """The answer, with the moment it was given masked."""
        response = await self.client.get(path, headers=_h(person))
        return response.status, _MOMENT.sub(r'"\1": "-"', await response.text())

    async def write(self, source: str, scope: str, outcome: str, *ago: int) -> None:
        now = int(time.time() * 1000)
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [
                {"source": source, "scope": scope, "event": "poll", "outcome": outcome,
                 "detail": DETAIL, "at_ms": now - minutes * MINUTE} for minutes in ago])


@pytest.fixture
async def door(clean_pg_url: str, aiohttp_client: Any, tmp_path: Path) -> AsyncIterator[Door]:
    world = await _seeded(tmp_path)
    engine = create_sql_engine(clean_pg_url)
    routes = public_routes(
        bindings=world.bindings, sessions=world.sessions, topology=world.topology,
        authority=world.authority,
        recorded_health=RecordedHealth(PARTS, SqlHealthHistory(engine)))
    app = build_public_door(routes=routes, metrics=world.metrics, bindings=world.bindings,
                            sessions=world.sessions)
    try:
        yield Door(await aiohttp_client(app), world, engine, routes)
    finally:
        await engine.dispose()


async def _recorded(door: Door) -> None:
    await door.write("signal", "", "up", *range(30, 12, -1))
    await door.write("signal", "", "down", *range(12, -1, -1))
    await door.write("presence", CIRCLE, "banned", 10, 5)
    await door.write("activity.steam", STATUS_SCOPE, "ok", *range(30, 0, -1))
    for account in (ACCOUNT, "another"):
        await door.write("activity.steam", account, "ok", *range(30, 0, -1))


async def test_whoever_manages_anything_gets_the_same_answer(door: Door) -> None:
    await _recorded(door)
    for path in (HEALTH, f"{HEALTH}/positions", PAST):
        status, one_space = await door.get(path, "spaceadmin")
        assert status == 200 and json.loads(one_space)["outcome"] == "ok"
        assert await door.get(path, "wsadmin") == (status, one_space)
        assert await door.get(path, "roomadmin") == (status, one_space)

    listed = json.loads((await door.get(HEALTH, "spaceadmin"))[1])["payload"]
    assert [(item["id"], item["state"], item["reason"]) for item in listed["items"]] == [
        ("activity", "ok", None), ("platform.signal", "unavailable", None),
        ("positions", "unavailable", "refused")]
    assert {item["last_event_at"] for item in listed["items"]} == {None}


async def test_a_person_who_manages_nothing_gets_what_resources_gives_them(door: Door) -> None:
    await _recorded(door)
    status, body = await door.get("/v1/management/resources", "viewer")
    refused = json.loads(body)
    assert refused["outcome"] == "nothing_found"
    for path in (HEALTH, f"{HEALTH}/platform.signal", PAST, f"{HEALTH}/never/interruptions"):
        got_status, got = await door.get(path, "viewer")
        answer = json.loads(got)
        assert answer.pop("from")["source"] == "system.health"
        assert (got_status, answer) == (status, {k: v for k, v in refused.items() if k != "from"})


async def test_a_caller_who_is_no_person_as_mcp_is_has_no_such_route(
    door: Door, aiohttp_client: Any,
) -> None:
    service = ServiceRegistration(
        name="client", contracts=frozenset({ContractName.SYSTEM}), kinds=frozenset(),
        sources=frozenset(), platform_account=None)
    others = {CallerKind.OPERATOR: Caller(CallerKind.OPERATOR),
              CallerKind.SERVICE: Caller(CallerKind.SERVICE, service=service)}
    assert set(others) == set(CallerKind) - {CallerKind.PERSON}
    for caller in others.values():
        client = await aiohttp_client(build_door(
            routes=door.routes, identify=lambda _token, caller=caller: caller,
            record=lambda *_: None, trace_id=lambda: None))
        for path in (HEALTH, f"{HEALTH}/platform.signal", PAST):
            response = await client.get(path, headers=_h("anyone"))
            assert (response.status, await response.json()) == (404, {"error": "not_found"})


@pytest.mark.parametrize("path", [HEALTH, f"{HEALTH}/platform.signal", PAST])
async def test_an_action_lost_while_it_was_asked_releases_nothing(door: Door, path: str) -> None:
    await _recorded(door)
    door.world.grants.lose = _allow("unitadmin", Action.MANAGE_GRANTS, FAMILY)
    status, body = await door.get(path, "unitadmin")
    assert (status, json.loads(body)["payload"]) == (503, None)
    assert json.loads((await door.get(path, "unitadmin"))[1])["outcome"] == "nothing_found"


async def test_a_part_that_is_off_or_never_was_is_nothing_found(door: Door) -> None:
    await _recorded(door)
    await door.write("discord", "", "up", 1)
    for part in ("platform.discord", "social", "presence", "model"):
        for path in (f"{HEALTH}/{part}", f"{HEALTH}/{part}/interruptions"):
            status, body = await door.get(path, "spaceadmin")
            assert (status, json.loads(body)["outcome"]) == (200, "nothing_found")


async def test_interruptions_say_which_time_they_speak_for(door: Door) -> None:
    await _recorded(door)
    payload = json.loads((await door.get(PAST, "spaceadmin"))[1])["payload"]
    listed = json.loads((await door.get(HEALTH, "spaceadmin"))[1])["payload"]["items"]
    bridge = next(item for item in listed if item["id"] == "platform.signal")
    (item,) = payload["items"]
    assert set(item) == {"state", "reason", "from", "until"}
    assert (item["state"], item["from"]) == ("unavailable", bridge["since"])
    assert payload["complete"] is True and payload["next_cursor"] is None
    assert payload["covers"]["since"] == bridge["recorded_since"]

    raw = await door.client.get(PAST, headers=_h("spaceadmin"))
    answer = await raw.json()
    assert answer["payload"]["items"][0]["until"] is None
    assert answer["payload"]["covers"]["until"][:23] == answer["when"][:23]

    status, _ = await door.get(f"{PAST}?since=2026-01-01T00:00:00", "spaceadmin")
    assert status == 400, "a time without a zone is refused"


async def test_a_failed_read_has_the_shape_that_resources_gives(door: Door) -> None:
    await _recorded(door)
    door.world.grants.lose = _allow("unitadmin", Action.MANAGE_GRANTS, FAMILY)
    status, body = await door.get("/v1/management/resources", "unitadmin")
    expected = json.loads(body)
    own = expected.pop("from")
    assert status == 503 and expected["outcome"] == "unavailable"
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE source_health RENAME COLUMN outcome TO lost"))
    try:
        for path in (HEALTH, f"{HEALTH}/activity", PAST):
            got, body = await door.get(path, "spaceadmin")
            answer = json.loads(body)
            source = answer.pop("from")
            assert (got, answer) == (503, expected)
            assert source == {**own, "source": "system.health", "failed": ["system.health"]}
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE source_health RENAME COLUMN lost TO outcome"))


async def test_no_account_circle_or_error_text_leaves_the_record(
    door: Door, caplog: pytest.LogCaptureFixture, exported_spans: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    await _recorded(door)
    caplog.clear()
    paths = (HEALTH, *(f"{HEALTH}/{part.id}/interruptions" for part in PARTS))
    said = [await door.get(path, "wsadmin") for path in paths]
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE source_health RENAME COLUMN outcome TO lost"))
    try:
        said += [await door.get(path, "wsadmin") for path in paths]
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE source_health RENAME COLUMN lost TO outcome"))
    spans = [(span.name, dict(span.attributes or {}), [e.attributes for e in span.events])
             for span in exported_spans.get_finished_spans()]
    everything = repr((said, spans, door.world.metrics.snapshot(), [
        record.getMessage() for record in caplog.records if record.name.startswith("nora")]))
    assert "health" in everything
    for secret in (CIRCLE, ACCOUNT, "another", DETAIL, "wsadmin", "activity.steam"):
        assert secret not in everything.replace("token-wsadmin", "")


async def test_a_part_that_is_on_and_was_never_recorded_is_unknown(door: Door) -> None:
    body = json.loads((await door.get(f"{HEALTH}/positions", "spaceadmin"))[1])
    assert body["payload"] == {
        "id": "positions", "state": "unknown", "reason": None, "since": None,
        "last_event_at": None, "recorded_since": None}
