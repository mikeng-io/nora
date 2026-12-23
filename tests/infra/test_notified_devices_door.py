"""`management` `notified-devices` on the public door over Postgres: who reads, adds and removes a
device, what an answer never holds, and that an open portal is stored while a browser holds it."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_operations, public_routes
from nora.conversation import (
    DeviceNotifications,
    LookedAt,
    SqlNotifiedDevices,
    SqlOpenPortals,
)
from nora.domain.api import SESSION_COOKIE_NAME, Caller, CallerKind, ContractName
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.changes import CHANGES_CHANNEL, Change, decode_change
from nora.infra.push_keys import new_key_pair
from nora.infra.sql.engine import create_sql_engine, listen_dsn
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE, PORTAL_OPEN
from nora.obs.metrics import Metrics
from nora.people import OwnChangeAudience, live_session_ids
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import ChangeHub, ChangesRoute
from tests.web.test_live_changes_api import TIMINGS
from tests.web.test_management_operations_v1 import _person

DEVICES = "/v1/management/notified-devices"
OPERATIONS = "/v1/management/operations"
PORTAL = "https://portal.example"
PUBLIC_KEY = new_key_pair()[0]
ADDRESS = "https://push.example/send/fixture-address"
RENEWED = ADDRESS + "-renewed"
PHONE, LAPTOP, BOB, OLD = "t-phone", "t-laptop", "t-bob", "t-old"


@dataclass
class Door:
    client: Any
    engine: Any
    sessions: FakeSessionAuthority
    bindings: FakeBindingStore
    url: str

    async def get(self, path: str, token: str = PHONE) -> tuple[int, dict[str, Any]]:
        answer = await self.client.get(path, headers={"Authorization": f"Bearer {token}"})
        return answer.status, await answer.json()

    async def post(self, body: dict[str, Any], token: str = PHONE) -> tuple[int, dict[str, Any]]:
        answer = await self.client.post(OPERATIONS, json=body,
                                        headers={"Authorization": f"Bearer {token}"})
        return answer.status, await answer.json()

    async def devices(self, token: str = PHONE) -> list[dict[str, Any]]:
        status, body = await self.get(DEVICES, token)
        assert status == 200 and body["outcome"] == "ok"
        items: list[dict[str, Any]] = body["payload"]["items"]
        return items


def _add(address: str = ADDRESS, label: str = "Fixture phone") -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": "add_notified_device", "endpoint": address, "label": label}


def _renew(device: str, address: str = RENEWED) -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": "renew_notified_device", "subject": device,
            "endpoint": address}


def _remove(device: str) -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": "remove_notified_device", "subject": device}


async def _opened(url: str, aiohttp_client: Any, key: str | None) -> Door:
    bindings, sessions, metrics = FakeBindingStore(), FakeSessionAuthority(), Metrics()
    await _person(bindings, sessions, "alice", {})
    await _person(bindings, sessions, "bob", {})
    now = datetime.now(UTC)
    for token, person, ago in ((PHONE, "alice", 0), (LAPTOP, "alice", 0), (BOB, "bob", 0),
                               (OLD, "alice", 3600)):
        proved = now - timedelta(seconds=ago)
        sessions.mint(token, PersonSession(
            f"s-{token}", person, proved, now + timedelta(days=1), ("code",),
            proofs=(SessionProof(completed_at=proved, second_factor=False),)))
    engine = create_sql_engine(url)

    async def _live(person: str) -> frozenset[str] | None:
        return await live_session_ids(person, bindings=bindings, sessions=sessions)

    notifications = DeviceNotifications(
        devices=SqlNotifiedDevices(engine), live_sessions=_live, public_key=key)
    hub = ChangeHub({}, TIMINGS)
    hub.listening(True)

    async def _noop() -> None:
        return None

    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions, notifications=notifications),
        operations=public_operations(bindings=bindings, sessions=sessions,
                                     statements=FakeStatementRecord(),
                                     fresh_proof_seconds=300, notifications=notifications),
        metrics=metrics, bindings=bindings, sessions=sessions, portal_origin=PORTAL,
        changes=ChangesRoute(hub=hub, start=_noop, stop=_noop,
                             looked_at=LookedAt(SqlOpenPortals(engine))))
    return Door(await aiohttp_client(app), engine, sessions, bindings, url)


@pytest.fixture
async def door(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[Door]:
    opened = await _opened(clean_pg_url, aiohttp_client, PUBLIC_KEY)
    yield opened
    await opened.client.close()
    await opened.engine.dispose()


async def test_a_browser_is_added_listed_as_current_read_back_and_removed(door: Door) -> None:
    asked = _add()
    status, body = await door.post(asked)
    assert status == 200 and body["outcome"] == "complete"
    record = body["payload"]
    device = record["subject"]
    assert record == {"id": asked["id"], "kind": "add_notified_device", "subject": device,
                      "outcome": "complete", "reason": None, "recorded_at": record["recorded_at"]}
    (item,) = await door.devices()
    assert item == {"id": device, "label": "Fixture phone", "session": f"s-{PHONE}",
                    "added_at": item["added_at"], "current": True}
    assert (await door.get(f"{DEVICES}/{device}", LAPTOP))[1]["payload"]["current"] is False
    assert (await door.get(f"{OPERATIONS}/{asked['id']}"))[1]["payload"] == record
    assert (await door.post(_remove(device), LAPTOP))[1]["outcome"] == "complete"
    assert await door.devices() == []


async def test_two_devices_are_listed_in_the_order_they_were_added(door: Door) -> None:
    await door.post(_add())
    await door.post(_add(ADDRESS + "-2", "Fixture laptop"), LAPTOP)
    assert [item["label"] for item in await door.devices()] == ["Fixture phone", "Fixture laptop"]


async def test_somebody_elses_device_looks_like_one_that_does_not_exist(door: Door) -> None:
    asked = _add()
    device = (await door.post(asked))[1]["payload"]["subject"]
    assert await door.devices(BOB) == []
    answers = []
    for named in (device, str(uuid4())):
        _, read = await door.get(f"{DEVICES}/{named}", BOB)
        _, refused = await door.post(_remove(named), BOB)
        assert refused["payload"]["subject"] == named
        answers.append((read["outcome"], read["payload"], refused["outcome"],
                        refused["payload"]["reason"]))
    assert answers == [("nothing_found", None, "rejected", "no_such_device")] * 2
    assert (await door.get(f"{OPERATIONS}/{asked['id']}", BOB))[1]["outcome"] == "nothing_found"
    assert len(await door.devices()) == 1


async def test_adding_needs_fresh_proof_and_removing_does_not(door: Door) -> None:
    status, body = await door.post(_add(), OLD)
    assert status == 403 and body == {
        "error": "fresh_proof_required", "step": "sign_in", "steps": ["code"]}
    device = (await door.post(_add()))[1]["payload"]["subject"]
    assert (await door.post(_remove(device), OLD))[1]["outcome"] == "complete"


async def test_sent_twice_it_is_done_once_and_another_effect_is_refused(door: Door) -> None:
    asked = _add()
    first, again = (await door.post(asked))[1], (await door.post(asked))[1]
    assert first["payload"] == again["payload"] and len(await door.devices()) == 1
    status, other = await door.post({**asked, "label": "Another label"})
    assert status == 200 and other["outcome"] == "rejected"
    assert other["payload"]["reason"] == "operation_conflict"
    _, kind = await door.post({"id": asked["id"], "kind": "end_session", "subject": "s-t-laptop"})
    assert kind["outcome"] == "rejected"  # an identity is one owner's
    assert [item["label"] for item in await door.devices()] == ["Fixture phone"]


async def test_the_same_browser_added_again_is_the_same_device(door: Door) -> None:
    device = (await door.post(_add()))[1]["payload"]["subject"]
    (first,) = await door.devices()
    for again, token in ((_add(label="Renamed"), PHONE), (_add(ADDRESS + "-new"), PHONE),
                         (_add(ADDRESS + "-new"), LAPTOP)):  # signed in once more
        assert (await door.post(again, token))[1]["payload"]["subject"] == device
        (item,) = await door.devices(token)
        assert (item["id"], item["label"], item["session"], item["added_at"], item["current"]) == (
            device, again["label"], f"s-{token}", first["added_at"], True)


async def _address(door: Door, device: str) -> str:
    async with door.engine.connect() as conn:
        return str(await conn.scalar(sa.select(NOTIFIED_DEVICE.c.address).where(
            NOTIFIED_DEVICE.c.id == UUID(device))))


async def test_a_browser_renews_its_own_address_without_fresh_proof(door: Door) -> None:
    device = (await door.post(_add()))[1]["payload"]["subject"]
    held = door.sessions.by_token[PHONE]
    door.sessions.mint(PHONE, replace(held, proofs=door.sessions.by_token[OLD].proofs))
    assert (await door.post(_add()))[0] == 403  # its proof is an hour old
    asked = _renew(device)
    _, body = await door.post(asked)
    assert body["outcome"] == "complete" and body["payload"]["subject"] == device
    assert await _address(door, device) == RENEWED
    assert (await door.post(asked))[1]["payload"] == body["payload"]
    (item,) = await door.devices()
    assert (item["id"], item["label"]) == (device, "Fixture phone")


async def test_only_the_devices_own_session_renews_it_and_to_no_address_in_use(
    door: Door,
) -> None:
    device = (await door.post(_add()))[1]["payload"]["subject"]
    other = (await door.post(_add(ADDRESS + "-bob"), BOB))[1]["payload"]["subject"]
    for asked, token in ((_renew(device), LAPTOP), (_renew(device), BOB),
                         (_renew(str(uuid4())), PHONE), (_renew(device, ADDRESS + "-bob"), PHONE)):
        _, body = await door.post(asked, token)
        assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "no_such_device")
    assert await _address(door, device) == ADDRESS
    assert await _address(door, other) == ADDRESS + "-bob"


async def test_a_change_of_devices_tells_its_person_alone_and_not_which(door: Door) -> None:
    mine, theirs = [await OwnChangeAudience().reach(p) for p in ("alice", "bob")]
    heard: list[str] = []
    raw = await asyncpg.connect(listen_dsn(door.url))
    try:
        await raw.add_listener(CHANGES_CHANNEL, lambda *said: heard.append(said[3]))
        device = (await door.post(_add()))[1]["payload"]["subject"]
        await door.post(_remove(str(uuid4())))  # refused, so nothing changed
        await door.post(_renew(device))
        await SqlNotifiedDevices(door.engine).forget_sessions("alice", f"s-{PHONE}")
        await SqlNotifiedDevices(door.engine).forget_sessions("alice", f"s-{PHONE}")  # gone
        await raw.fetchval("SELECT 1")  # what was sent before is delivered with this answer
    finally:
        await raw.close()
    changes = [decode_change(payload) for payload in heard]
    assert changes == [Change(ContractName.MANAGEMENT, ("notified-devices",), ("alice",))] * 3
    assert all(mine.sees(c) and not theirs.sees(c) for c in changes if c is not None)
    assert device not in "".join(heard)


async def test_a_browser_that_changes_hands_is_told_to_both_people(door: Door) -> None:
    await door.post(_add())
    heard: list[str] = []
    raw = await asyncpg.connect(listen_dsn(door.url))
    try:
        await raw.add_listener(CHANGES_CHANNEL, lambda *said: heard.append(said[3]))
        assert (await door.post(_add(), BOB))[1]["outcome"] == "complete"
        await raw.fetchval("SELECT 1")
    finally:
        await raw.close()
    changes = [decode_change(payload) for payload in heard]
    assert sorted(c.scope for c in changes if c is not None) == [("alice",), ("bob",)]
    assert await door.devices() == []


@pytest.mark.parametrize("live", [frozenset(), None])
async def test_a_session_that_ended_since_it_asked_adds_and_renews_nothing(
    door: Door, live: frozenset[str] | None,
) -> None:
    device = (await door.post(_add()))[1]["payload"]["subject"]

    async def _now(_person: str) -> frozenset[str] | None:
        return live

    asks = Caller(CallerKind.PERSON, person_id="alice", session_id=f"s-{PHONE}")
    late = DeviceNotifications(devices=SqlNotifiedDevices(door.engine), live_sessions=_now,
                               public_key=PUBLIC_KEY)
    for answer in (
        await late.add(asks, operation_id=uuid4(), address=RENEWED, label="Late"),
        await late.renew(asks, operation_id=uuid4(), device=UUID(device), address=RENEWED),
    ):
        assert answer.outcome.value == "unavailable"
    assert await _address(door, device) == ADDRESS


async def test_an_id_that_became_another_persons_has_no_live_session(door: Door) -> None:
    held = await live_session_ids("alice", bindings=door.bindings, sessions=door.sessions)
    assert held == {f"s-{t}" for t in (PHONE, LAPTOP, OLD)}
    door.bindings.aliases["alice"] = "bob"
    assert await live_session_ids(
        "alice", bindings=door.bindings, sessions=door.sessions) == frozenset()


async def test_ending_a_session_takes_its_device_from_the_list(door: Door) -> None:
    device = (await door.post(_add()))[1]["payload"]["subject"]
    ended = {"id": str(uuid4()), "kind": "end_session", "subject": f"s-{PHONE}"}
    assert (await door.post(ended, LAPTOP))[1]["outcome"] == "complete"
    assert await door.devices(LAPTOP) == []
    assert (await door.get(f"{DEVICES}/{device}", LAPTOP))[1]["outcome"] == "nothing_found"


@pytest.mark.parametrize("address", [
    "https://10.0.0.8/x", "https://169.254.169.254/x", "http://push.example/x",
    "https://localhost/x"])
async def test_an_address_inside_or_without_tls_is_refused_and_stored_nowhere(
    door: Door, address: str,
) -> None:
    assert (await door.post(_add(address)))[0] == 400
    async with door.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(NOTIFIED_DEVICE)) == 0


async def test_the_address_is_in_no_answer_and_neither_it_nor_the_session_in_a_log(
    door: Door, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        asked = _add()
        said = [await door.post(asked), await door.get(DEVICES),
                await door.get(f"{OPERATIONS}/{asked['id']}")]
        await door.engine.dispose()
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("nora"))
    assert ADDRESS not in json.dumps(said)
    assert ADDRESS not in logs and f"s-{PHONE}" not in logs


async def test_what_cannot_be_read_is_unavailable_and_never_empty(
    door: Door, monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _add()
    await door.post(asked)

    async def _down(*_: Any, **__: Any) -> Any:
        raise RuntimeError("synthetic outage")

    monkeypatch.setattr(SqlNotifiedDevices, "of_person", _down)
    monkeypatch.setattr(SqlNotifiedDevices, "operation", _down)
    monkeypatch.setattr(SqlNotifiedDevices, "add", _down)
    for status, body in (await door.get(DEVICES), await door.get(f"{OPERATIONS}/{asked['id']}"),
                         await door.post(_add())):
        assert status == 503 and body["outcome"] == "unavailable" and body["payload"] is None


async def test_while_off_nothing_is_added_and_what_is_stored_can_be_removed(
    door: Door, clean_pg_url: str, aiohttp_client: Any,
) -> None:
    off = await _opened(clean_pg_url, aiohttp_client, None)
    try:
        device = (await door.post(_add()))[1]["payload"]["subject"]
        for asked in (_add(ADDRESS + "-2"), _renew(device)):
            status, refused = await off.post(asked)
            assert status == 200 and refused["outcome"] == "unsupported"
            assert refused["payload"] is None
        assert [i["id"] for i in await off.devices()] == [device]  # it can still be removed
        assert (await off.post(_remove(device)))[1]["outcome"] == "complete"
    finally:
        await off.client.close()
        await off.engine.dispose()


async def _open_portals(door: Door, wanted: int) -> list[str]:
    """Who is stored as looking, once `wanted` rows are there or five seconds went by."""
    found: list[str] = []
    for _ in range(100):
        async with door.engine.connect() as conn:
            found = list(await conn.scalars(sa.select(PORTAL_OPEN.c.person_id).where(
                PORTAL_OPEN.c.until > sa.func.now())))
        if len(found) == wanted:
            break
        await asyncio.sleep(0.05)
    return found


async def test_a_browser_holding_the_live_connection_counts_as_looking_until_it_hangs_up(
    door: Door,
) -> None:
    cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={PHONE}", "Origin": PORTAL}
    held = await door.client.get("/v1/changes", headers=cookie)
    assert held.status == 200 and await _open_portals(door, 1) == ["alice"]
    held.close()  # nothing is written to it for ten seconds more
    assert await _open_portals(door, 0) == []


async def test_a_command_line_that_follows_changes_is_no_portal(door: Door) -> None:
    line = await door.client.get("/v1/changes", headers={"Authorization": f"Bearer {PHONE}"})
    browser = await door.client.get(
        "/v1/changes", headers={"Cookie": f"{SESSION_COOKIE_NAME}={BOB}", "Origin": PORTAL})
    assert line.status == browser.status == 200
    assert await _open_portals(door, 1) == ["bob"]
    line.close()
    browser.close()
