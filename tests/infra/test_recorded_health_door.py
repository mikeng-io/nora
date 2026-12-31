"""The public door's `system` `health` over the record in Postgres: who is answered, with what,
and what never leaves (docs/design/web/status.md)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.egress import mask_coordinates
from nora.app.api import build_public_door, public_routes
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.config import OnlineConfig, PresenceConfig
from nora.domain.access_contract import Action
from nora.domain.api import Caller, CallerKind, ContractName, ServiceRegistration
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.web.v1 import build_door
from tests.builders import override_config
from tests.infra.test_health_history import MINUTE
from tests.web.test_management_reach_api import (
    FAMILY,
    GUILD,
    HALL,
    World,
    _allow,
    _h,
    _seeded,
)

HEALTH = "/v1/system/health"
PAST = f"{HEALTH}/platform.signal/interruptions"
EVERY_PART = ("activity", "messages", "model", "platform.signal", "positions")
CIRCLE, ACCOUNT, DETAIL = "c1", "generated-account-digest", "generated error text"
_LOSE = "ALTER TABLE source_health_stretch RENAME COLUMN outcome TO lost"
_FIND = "ALTER TABLE source_health_stretch RENAME COLUMN lost TO outcome"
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
async def door(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> AsyncIterator[Door]:
    async with _opened(
            await _seeded(tmp_path), clean_pg_url, aiohttp_client, example_config) as opened:
        yield opened


@asynccontextmanager
async def _opened(
    world: World, clean_pg_url: str, aiohttp_client: Any, example_config: Any,
) -> AsyncIterator[Door]:
    engine = create_sql_engine(clean_pg_url)
    parts = recorded_parts(override_config(example_config, {
        "presence": PresenceConfig(enabled=True, managed_circle_ids=(CIRCLE,)),
        "online": OnlineConfig(enabled=True)}))
    assert tuple(part.id for part in parts) == EVERY_PART
    routes = public_routes(
        bindings=world.bindings, sessions=world.sessions, topology=world.topology,
        authority=world.authority,
        recorded_health=RecordedHealth(parts, SqlHealthHistory(engine)))
    app = build_public_door(routes=routes, metrics=world.metrics, bindings=world.bindings,
                            sessions=world.sessions)
    try:
        yield Door(await aiohttp_client(app), world, engine, routes)
    finally:
        await engine.dispose()


async def _recorded(door: Door) -> None:
    await door.write("signal", "", "up", *range(30, 12, -1))
    await door.write("signal", "", "down", *range(12, -1, -1))
    await door.write("messages", STATUS_SCOPE, "up", *range(30, 0, -1))
    await door.write("model", STATUS_SCOPE, "up", *range(30, 3, -1))
    await door.write("model", STATUS_SCOPE, "down", *range(3, -1, -1))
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
        ("activity", "ok", None), ("messages", "ok", None), ("model", "unavailable", None),
        ("platform.signal", "unavailable", None), ("positions", "unavailable", "refused")]
    assert {item["last_event_at"] for item in listed["items"]} == {None}


def _shown(part: str, state: str, since: str | None = None) -> dict[str, Any]:
    return {"id": part, "state": state, "reason": None, "since": since, "last_event_at": None,
            "first_recorded_at": None}


async def test_everyone_else_signed_in_is_shown_how_she_is_and_nothing_of_a_person(
    door: Door,
) -> None:
    await _recorded(door)
    await door.write("messages", STATUS_SCOPE, "down", 0)
    whole = {item["id"]: item for item in json.loads(
        (await door.get(HEALTH, "spaceadmin"))[1])["payload"]["items"]}
    assert whole["positions"]["reason"] and whole["positions"]["since"], "there is more to it"
    items = [_shown("messages", "unavailable", whole["messages"]["since"]),
             _shown("model", "unavailable", whole["model"]["since"]),
             _shown("platform.signal", "unavailable", whole["platform.signal"]["since"]),
             _shown("positions", "unavailable")]
    assert all(item["since"] for item in items[:3])
    for person in ("viewer", "bob", "carol", "alice"):
        status, body = await door.get(HEALTH, person)
        assert (status, json.loads(body)["payload"]) == (
            200, {"items": items, "order": "id", "next_cursor": None, "complete": True})
        for item in items:
            _, body = await door.get(f"{HEALTH}/{item['id']}", person)
            assert json.loads(body)["payload"] == item


@pytest.mark.parametrize(("outcome", "state"), [
    ("not_asked", "unknown"), ("no_model", "unavailable")])
async def test_why_her_model_is_not_known_or_not_there_is_told_to_everyone_and_no_other_reason(
    door: Door, outcome: str, state: str,
) -> None:
    await door.write("model", STATUS_SCOPE, outcome, 2, 1, 0)
    await door.write("presence", CIRCLE, "banned", 1)
    await door.write("signal", "", "signed_out", 1, 0)
    reasons = {}
    for person in ("spaceadmin", "viewer"):
        items = json.loads((await door.get(HEALTH, person))[1])["payload"]["items"]
        reasons[person] = {item["id"]: item["reason"] for item in items if item["reason"]}
        assert next(item["state"] for item in items if item["id"] == "model") == state
    assert reasons == {
        "spaceadmin": {"model": outcome, "positions": "refused", "platform.signal": "signed_out"},
        "viewer": {"model": outcome}}


async def test_activity_is_a_part_that_does_not_exist_for_who_may_not_manage(door: Door) -> None:
    await _recorded(door)
    never = await door.get(f"{HEALTH}/never", "viewer")
    assert (never[0], json.loads(never[1])["outcome"]) == (200, "nothing_found")
    assert await door.get(f"{HEALTH}/activity", "viewer") == never
    assert json.loads((await door.get(f"{HEALTH}/activity", "spaceadmin"))[1])["outcome"] == "ok"

    nothing = await door.get(f"{HEALTH}/never/interruptions", "viewer")
    assert (nothing[0], json.loads(nothing[1])["outcome"]) == (200, "nothing_found")
    for part in EVERY_PART:
        assert await door.get(f"{HEALTH}/{part}/interruptions", "viewer") == nothing


async def test_the_answer_follows_what_the_caller_holds_at_the_next_read(door: Door) -> None:
    await _recorded(door)
    lesser, whole = await door.get(HEALTH, "viewer"), await door.get(HEALTH, "spaceadmin")
    assert lesser != whole
    held = _allow("viewer", Action.MANAGE_MEMBERS, FAMILY)
    await door.world.add(held)
    assert await door.get(HEALTH, "viewer") == whole
    door.world.grants.lose = held
    assert (await door.get(HEALTH, "viewer"))[0] == 503, "lost while it was asked"
    assert await door.get(HEALTH, "viewer") == lesser


@pytest.mark.parametrize("person", ["viewer", "spaceadmin"])
async def test_nothing_is_shown_while_nobody_can_tell_who_may_manage(
    door: Door, person: str,
) -> None:
    await _recorded(door)
    door.world.grants.down = True
    for path in (HEALTH, f"{HEALTH}/positions", f"{HEALTH}/activity", PAST):
        status, body = await door.get(path, person)
        assert (status, json.loads(body)["payload"]) == (503, None)


async def test_whoever_manages_only_a_room_that_was_never_listed_gets_the_lesser_answer(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> None:
    """The door never lists a server's channels, so «nobody can tell» would hold for everyone."""
    world = World(tmp_path)
    world.directory.failing.add(GUILD)
    # Nora, who has listed them, over the same stores: only she can put the grant in force.
    nora = World(tmp_path, bindings=world.bindings, sessions=world.sessions,
                 statements=world.statements, grants=world.grants)
    for person in ("roomadmin", "viewer"):
        await nora.person(person, person.title())
    await nora.add(_allow("roomadmin", Action.MANAGE_GRANTS, HALL))
    async with _opened(world, clean_pg_url, aiohttp_client, example_config) as door:
        await _recorded(door)
        status, body = await door.get(HEALTH, "roomadmin")
        assert (status, json.loads(body)["outcome"]) == (200, "ok")
        assert (status, body) == await door.get(HEALTH, "viewer")
        world.directory.failing.clear()
        assert await door.get(HEALTH, "roomadmin") != (status, body), "it is listed now"


async def test_who_is_not_signed_in_is_refused(door: Door) -> None:
    await _recorded(door)
    for path in (HEALTH, f"{HEALTH}/positions", PAST):
        assert (await door.client.get(path)).status == 401


async def test_the_answer_for_everyone_takes_one_statement_and_no_history(door: Door) -> None:
    await _recorded(door)
    said: list[str] = []
    sa.event.listen(door.engine.sync_engine, "before_cursor_execute",
                    lambda _c, _cur, statement, *_: said.append(statement))
    for path, statements in ((HEALTH, 1), (f"{HEALTH}/positions", 1), (PAST, 0),
                             (f"{HEALTH}/activity", 0)):
        said.clear()
        assert (await door.get(path, "viewer"))[0] == 200
        assert len(said) == statements, path


async def test_a_caller_who_is_nobodys_has_no_such_route(
    door: Door, aiohttp_client: Any,
) -> None:
    service = ServiceRegistration(
        name="client", contracts=frozenset({ContractName.SYSTEM}), kinds=frozenset(),
        sources=frozenset(), platform_account=None)
    others = {CallerKind.OPERATOR: Caller(CallerKind.OPERATOR),
              CallerKind.SERVICE: Caller(CallerKind.SERVICE, service=service)}
    assert set(others) == set(CallerKind) - {CallerKind.PERSON, CallerKind.MCP}
    for caller in others.values():
        client = await aiohttp_client(build_door(
            routes=door.routes, identify=lambda _token, caller=caller: caller,
            record=lambda *_: None, trace_id=lambda: None))
        for path in (HEALTH, f"{HEALTH}/platform.signal", PAST):
            response = await client.get(path, headers=_h("anyone"))
            assert (response.status, await response.json()) == (404, {"error": "not_found"})


async def test_an_mcp_client_of_whoever_manages_is_told_as_everyone_is_and_not_of_people(
    door: Door, aiohttp_client: Any,
) -> None:
    await _recorded(door)
    assert "last_event_at" in (await door.get(HEALTH, "spaceadmin"))[1]
    caller = Caller(CallerKind.MCP, person_id="spaceadmin", client_sign_in_id="one",
                    kinds=frozenset())

    async def identify(_token: str) -> Caller:
        return caller

    client = await aiohttp_client(build_door(
        routes=door.routes, identify=identify, record=lambda *_: None, trace_id=lambda: None,
        mask=mask_coordinates))
    response = await client.get(HEALTH, headers=_h("anyone"))
    told = (await response.json())["payload"]["items"]
    everyone = json.loads((await door.get(HEALTH, "viewer"))[1])["payload"]["items"]
    assert told == [
        {field: part[field] for field in ("id", "state", "reason", "since")}
        for part in everyone if part["id"] not in ("activity", "positions")]
    assert "model" in {part["id"] for part in told}
    for part in ("activity", "positions"):
        body = await (await client.get(f"{HEALTH}/{part}", headers=_h("anyone"))).json()
        assert (body["outcome"], body["payload"]) == ("nothing_found", None)
    assert (await client.get(PAST, headers=_h("anyone"))).status == 404


@pytest.mark.parametrize("path", [HEALTH, f"{HEALTH}/platform.signal", PAST])
async def test_an_action_lost_while_it_was_asked_releases_nothing(door: Door, path: str) -> None:
    await _recorded(door)
    door.world.grants.lose = _allow("unitadmin", Action.MANAGE_GRANTS, FAMILY)
    status, body = await door.get(path, "unitadmin")
    assert (status, json.loads(body)["payload"]) == (503, None)
    assert await door.get(path, "unitadmin") == await door.get(path, "viewer")


async def test_a_part_that_is_off_or_never_was_is_nothing_found(door: Door) -> None:
    await _recorded(door)
    await door.write("discord", "", "up", 1)
    for part in ("platform.discord", "social", "presence", "reflection"):
        for path in (f"{HEALTH}/{part}", f"{HEALTH}/{part}/interruptions"):
            status, body = await door.get(path, "spaceadmin")
            assert (status, json.loads(body)["outcome"]) == (200, "nothing_found")


async def test_a_platform_that_was_never_set_up_is_no_part_of_status(door: Door) -> None:
    await door.write("signal", STATUS_SCOPE, "not_set_up", 0)
    for person in ("spaceadmin", "viewer"):
        listed = json.loads((await door.get(HEALTH, person))[1])["payload"]["items"]
        assert "platform.signal" not in [item["id"] for item in listed]
        for path in (f"{HEALTH}/platform.signal", PAST):
            body = (await door.get(path, person))[1]
            assert person != "spaceadmin" or json.loads(body)["outcome"] == "nothing_found"
    _, body = await door.get(f"{HEALTH}/platform.signal", "viewer")
    assert json.loads(body)["outcome"] == "nothing_found"


@pytest.mark.parametrize("scope, outcome", [("", "up"), (STATUS_SCOPE, "down")])
async def test_a_platform_set_up_since_is_part_of_status_again(
    door: Door, scope: str, outcome: str,
) -> None:
    await door.write("signal", STATUS_SCOPE, "not_set_up", 5)
    await door.write("signal", scope, outcome, 0)
    listed = json.loads((await door.get(HEALTH, "spaceadmin"))[1])["payload"]["items"]
    assert "platform.signal" in [item["id"] for item in listed]


async def test_interruptions_say_which_time_they_speak_for(door: Door) -> None:
    await _recorded(door)
    payload = json.loads((await door.get(PAST, "spaceadmin"))[1])["payload"]
    listed = json.loads((await door.get(HEALTH, "spaceadmin"))[1])["payload"]["items"]
    bridge = next(item for item in listed if item["id"] == "platform.signal")
    (item,) = payload["items"]
    assert set(item) == {"state", "reason", "since", "until"}
    assert (item["state"], item["since"]) == ("unavailable", bridge["since"])
    assert payload["complete"] is True and payload["next_cursor"] is None
    assert payload["covers"]["since"] == bridge["first_recorded_at"]

    raw = await door.client.get(PAST, headers=_h("spaceadmin"))
    answer = await raw.json()
    assert answer["payload"]["items"][0]["until"] is None
    until, when = (
        datetime.fromisoformat(at) for at in (answer["payload"]["covers"]["until"], answer["when"]))
    assert timedelta(0) <= when - until < timedelta(milliseconds=1)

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
        await conn.execute(sa.text(_LOSE))
    try:
        for path in (HEALTH, f"{HEALTH}/activity", PAST):
            got, body = await door.get(path, "spaceadmin")
            answer = json.loads(body)
            source = answer.pop("from")
            assert (got, answer) == (503, expected)
            assert source == {**own, "source": "system.health", "failed": ["system.health"]}
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text(_FIND))


async def test_no_account_circle_or_error_text_leaves_the_record(
    door: Door, caplog: pytest.LogCaptureFixture, exported_spans: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    await _recorded(door)
    caplog.clear()
    paths = (HEALTH, *(f"{HEALTH}/{part}/interruptions" for part in EVERY_PART))
    said = [await door.get(path, person) for path in paths for person in ("wsadmin", "viewer")]
    async with door.engine.begin() as conn:
        await conn.execute(sa.text(_LOSE))
    try:
        said += [await door.get(path, "wsadmin") for path in paths]
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text(_FIND))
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
        "last_event_at": None, "first_recorded_at": None}
