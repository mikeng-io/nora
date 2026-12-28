"""A bridge's events handed over through `intake` on the real private door, into a real
Postgres, with no Redis (docs/design/platform/README.md, «Inbound» 3 to 5): one rule records an
event whichever way it came, the owner checks the envelope and the registration, and what it
refuses is kept nowhere."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.api import build_private_door, private_operations
from nora.app.bridge_queue import WorkRunner
from nora.app.bridge_reader import record_event, stream_name
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import BRIDGE_EVENT, BRIDGE_EVENT_ALIAS, BRIDGE_WORK
from nora.obs.metrics import Metrics
from nora.platform.bridge.envelope import (
    Envelope,
    canonical_digest,
    canonical_source_key,
    event_id,
)
from nora.platform.bridge.intake import (
    EventSetAside,
    IntakeRefusedError,
    IntakeSettings,
)
from nora.platform.bridge.journal import Journal
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.bridge.service import JournalCaptureSink, JournalPublisher
from nora.web.v1.services import Services, issue_service_credential

pytestmark = pytest.mark.integration

KEY = b"test-correlation-key"
PLATFORM, ACCOUNT, ROOM = "discord", "example-account", "100/200"
CREDENTIAL, RECOGNISER = issue_service_credential()
OTHER_CREDENTIAL, OTHER_RECOGNISER = issue_service_credential()
STRAY_CREDENTIAL, STRAY_RECOGNISER = issue_service_credential()
BRIDGE = ServiceRegistration(
    name="example-bridge", contracts=frozenset({ContractName.INTAKE}),
    kinds=frozenset({"intake.event"}), sources=frozenset({PLATFORM}),
    platform_account=f"{PLATFORM}:{ACCOUNT}")
OTHER = replace(BRIDGE, name="other-bridge", platform_account=f"{PLATFORM}:other-account")
STRAY = replace(BRIDGE, name="stray-bridge", sources=frozenset())
MARKER = "set-aside-marker-text"


def _envelope(body: str, ts: int, *, upstream: str | None = None, key_version: int = 1,
              account: str = ACCOUNT, sender: str = "300") -> Envelope:
    source = canonical_source_key(PLATFORM, account, ROOM, "message", upstream or str(ts))
    message = message_to_dict(NormalizedMessage(
        platform=PLATFORM, conversation_id=ROOM, conversation_type="group", sender_id=sender,
        sender_name="Sender", timestamp=ts, body=body, raw={"content": body},
        message_id=str(ts)))
    return Envelope(
        platform=PLATFORM, account_key=account, kind="message", source_key=source,
        event_id=event_id(source, key=KEY, key_version=key_version), conversation_id=ROOM,
        conversation_type="group", sender_id=sender, sender_name="Sender", sent_ms=ts,
        received_ms=ts + 1, queued_ms=ts + 2, time_quality="upstream", message=message,
        admission_rev=1)


@pytest.fixture
async def door(clean_pg_url, aiohttp_client):
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    metrics = Metrics()
    client = await aiohttp_client(build_private_door(
        routes=(), metrics=metrics, token="",
        operations=private_operations(SimpleNamespace(bridge_runtime=SimpleNamespace(
            store=store))),
        services=Services([(BRIDGE, RECOGNISER), (OTHER, OTHER_RECOGNISER),
                           (STRAY, STRAY_RECOGNISER)])))
    yield SimpleNamespace(store=store, client=client, metrics=metrics,
                          url=str(client.server.make_url("")))
    await store._engine.dispose()


async def _submit(door, envelope: Envelope | dict[str, Any], *, credential: str = CREDENTIAL,
                  op_id: str | None = None, kind: str = "event") -> tuple[int, dict[str, Any]]:
    fields = envelope.to_fields() if isinstance(envelope, Envelope) else envelope
    body = {"id": op_id or str(fields.get("event_id")), "kind": kind, "envelope": fields}
    resp = await door.client.post("/v1/intake/operations", json=body,
                                  headers={"Authorization": f"Bearer {credential}"})
    return resp.status, await resp.json()


async def _rows(store) -> dict[str, list[Any]]:
    async with store._engine.connect() as conn:
        return {name: (await conn.execute(sa.select(table))).mappings().all()
                for name, table in (("events", BRIDGE_EVENT), ("aliases", BRIDGE_EVENT_ALIAS),
                                    ("work", BRIDGE_WORK))}


async def test_an_event_by_either_route_records_one_event_one_work_and_one_answer(door) -> None:
    queued, handed = _envelope("by the queue", 1000), _envelope("by intake", 2000)
    async with door.store._engine.begin() as conn:
        first = await record_event(door.store, conn, queued,
                                   entry=(stream_name(PLATFORM, ACCOUNT), "1-0"))
    status, answer = await _submit(door, handed)
    assert (status, answer["outcome"]) == (200, "complete")
    assert answer["payload"] == {"id": handed.event_id, "kind": "event",
                                 "event_id": handed.event_id, "reason": None}

    for envelope, canonical in ((queued, first.event_id), (handed, handed.event_id)):
        again = await _submit(door, envelope)
        rotated = await _submit(door, replace(envelope, event_id=event_id(
            envelope.source_key, key=KEY, key_version=2)))
        for _, repeat in (again, rotated):
            assert (repeat["outcome"], repeat["payload"]["event_id"]) == ("complete", canonical)
    rows = await _rows(door.store)
    assert sorted(r["id"] for r in rows["events"]) == sorted([queued.event_id, handed.event_id])
    assert [(r["event_id"], r["kind"]) for r in rows["work"]] == [
        (queued.event_id, "ingest"), (handed.event_id, "ingest")]
    assert len(rows["aliases"]) == 2
    by_id = {r["id"]: r for r in rows["events"]}
    assert (by_id[handed.event_id]["stream"], by_id[handed.event_id]["stream_id"]) == (
        "intake", handed.event_id)
    assert "stream" not in rows["work"][1]["payload"]


async def test_an_arrival_is_unfinished_until_its_event_is_done(door) -> None:
    done, still_open = _envelope("done", 1000), _envelope("open", 2000)
    for envelope in (done, still_open):
        await _submit(door, envelope)
    async with door.store._engine.begin() as conn:
        await door.store.set_event_state(conn, done.event_id, "done")
    assert await door.store.unfinished_sources(platform=PLATFORM, account_key=ACCOUNT) == {
        canonical_digest(still_open.source_key)}
    assert not await door.store.unfinished_sources(platform=PLATFORM, account_key="other")


async def test_the_same_id_with_a_different_source_is_rejected_and_changes_nothing(door) -> None:
    held = _envelope("first", 1000)
    await _submit(door, held)
    before = await _rows(door.store)
    other = _envelope("second", 1001)
    status, answer = await _submit(door, replace(other, event_id=held.event_id))
    assert (status, answer["outcome"], answer["payload"]["reason"]) == (
        200, "rejected", "source_conflict")
    assert await _rows(door.store) == before


@pytest.mark.parametrize(("change", "reason"), [
    ({"v": 9}, "unknown_version"),
    ({"v": 2, "kind": "hologram"}, "unknown_kind"),
    ({"received_ms": "soon"}, "broken"),
    ({"admission_rev": "one"}, "broken"),
    ({"source_key": "not\x1fthis\x1fevent\x1fat\x1fall"}, "broken"),
    ({"message": {"body": "no platform"}}, "broken"),
    ({"sender_name": "nul\x00inside"}, "broken"),
    ({"message": {"body": "x" * 300_000}}, "too_large"),
])
async def test_a_broken_or_oversized_envelope_is_rejected_with_its_reason_and_kept_nowhere(
    door, caplog, change: dict[str, Any], reason: str,
) -> None:
    broken = {**_envelope(MARKER, 1000).to_fields(), **change}
    with caplog.at_level(logging.DEBUG):
        status, answer = await _submit(door, broken, op_id=_envelope(MARKER, 1000).event_id)
    assert (status, answer["outcome"], answer["payload"]["reason"]) == (200, "rejected", reason)
    assert (await _rows(door.store))["events"] == []
    assert MARKER not in caplog.text and "x" * 50 not in caplog.text
    assert MARKER not in door.metrics.render()
    status, answer = await _submit(door, _envelope("the next one", 1001))
    assert answer["outcome"] == "complete"


async def test_a_body_past_the_door_bound_is_refused_before_any_owner(door) -> None:
    status, _ = await _submit(door, {**_envelope("big", 1000).to_fields(),
                                     "message": {"body": "x" * 600_000}})
    assert status == 413
    assert (await _rows(door.store))["events"] == []


async def test_an_id_that_is_not_the_envelopes_own_is_rejected_as_broken(door) -> None:
    envelope = _envelope("named wrongly", 1000)
    _, answer = await _submit(door, envelope, op_id="v1:" + "0" * 64)
    assert (answer["outcome"], answer["payload"]["reason"]) == ("rejected", "broken")
    assert (await _rows(door.store))["events"] == []


@pytest.mark.parametrize(("who", "account"), [
    ("another account's bridge", ACCOUNT),
    ("the bridge, for another account", "other-account"),
    ("a bridge registered for no source", ACCOUNT),
])
async def test_a_service_submits_only_for_its_own_account_and_registered_sources(
    door, who: str, account: str,
) -> None:
    credential = {"another account's bridge": OTHER_CREDENTIAL,
                  "a bridge registered for no source": STRAY_CREDENTIAL}.get(who, CREDENTIAL)
    envelope = _envelope("not to be taken", 1000, account=account)
    status, answer = await _submit(door, envelope, credential=credential)
    assert (status, answer["outcome"], answer["payload"]) == (200, "denied", None)
    assert (await _rows(door.store))["events"] == []


async def test_a_service_cannot_submit_a_persons_kind(door) -> None:
    status, _ = await _submit(door, _envelope("as a person", 1000), kind="message")
    assert status in (400, 404)
    assert (await _rows(door.store))["events"] == []


async def test_a_record_reads_back_by_either_id_for_its_own_service_alone(door) -> None:
    first = _envelope("read me", 1000)
    rotated = replace(first, event_id=event_id(first.source_key, key=KEY, key_version=2))
    await _submit(door, first)
    await _submit(door, rotated)
    for alias in (first.event_id, rotated.event_id):
        own = await door.client.get(f"/v1/intake/operations/{alias}",
                                    headers={"Authorization": f"Bearer {CREDENTIAL}"})
        body = await own.json()
        assert (own.status, body["outcome"], body["payload"]["event_id"]) == (
            200, "ok", first.event_id)
        other = await door.client.get(f"/v1/intake/operations/{alias}",
                                      headers={"Authorization": f"Bearer {OTHER_CREDENTIAL}"})
        assert (await other.json())["outcome"] == "nothing_found"


async def test_a_lost_answer_is_sent_again_and_acts_once(door, tmp_path) -> None:
    producer = IntakeSettings(door.url, CREDENTIAL).producer(tmp_path / "journal.log")
    envelope = _envelope("answer lost", 1000)
    try:
        first = await producer.hand_over(envelope)  # its answer never reached the bridge
        again = await producer.hand_over(envelope)
    finally:
        await producer.close()
    assert first == again == envelope.event_id
    rows = await _rows(door.store)
    assert (len(rows["events"]), len(rows["work"])) == (1, 1)


async def test_a_wrong_credential_is_refused_and_a_broken_event_is_set_aside(door, tmp_path):
    stranger = IntakeSettings(door.url, issue_service_credential()[0]).producer(
        tmp_path / "stranger.log")
    producer = IntakeSettings(door.url, CREDENTIAL).producer(tmp_path / "journal.log")
    try:
        with pytest.raises(IntakeRefusedError):
            await stranger.hand_over(_envelope("unknown caller", 1000))
        with pytest.raises(EventSetAside):
            await producer.hand_over(replace(_envelope("bad", 1001), received_ms=-1))
    finally:
        await stranger.close()
        await producer.close()
    assert (stranger.refused, producer.refused) == ("not_signed_in", None)
    assert (await _rows(door.store))["events"] == []


class _AckSpy:
    """A Redis that records every acknowledgement it is asked for."""

    def __init__(self) -> None:
        self.acked: list[Any] = []

    async def xack(self, *args: Any) -> int:
        self.acked.append(args)
        return 1


async def test_the_discord_bridges_publisher_hands_over_without_redis_and_its_work_runs(
    door, harness, tmp_path,
) -> None:
    journal = Journal(tmp_path / "discord.journal")
    producer = IntakeSettings(door.url, CREDENTIAL).producer(tmp_path / "discord.journal")
    publisher = JournalPublisher(journal=journal, producer=producer, metrics=Metrics())
    sink = JournalCaptureSink(journal=journal, publisher=publisher)
    envelope = _envelope("hello over intake", 1000)
    task = asyncio.ensure_future(publisher.run())
    try:
        await sink.capture(envelope)
        for _ in range(100):
            if await door.store.event(envelope.event_id) is not None:
                break
            await asyncio.sleep(0.05)
    finally:
        publisher.stop()
        await task
        await producer.close()
    assert json.loads(producer.spool.position_path.read_text())["offset"] == 1

    spy = _AckSpy()
    runner = WorkRunner(
        store=door.store, redis=spy, ingest=harness.handler._dispatcher._ingest,
        engagement=harness._engagement, slots=harness._engagement._slots,
        adapters={PLATFORM: harness.sink}, metrics=harness.metrics)
    work = await door.store.claim_next(owner="w-intake", lease_seconds=60)
    assert work is not None and work.kind == "ingest" and work.event_id == envelope.event_id
    await runner._execute(work)
    async with door.store._engine.connect() as conn:
        state = (await conn.execute(sa.select(BRIDGE_WORK.c.state).where(
            BRIDGE_WORK.c.id == work.id))).scalar_one()
    assert state not in ("pending", "running")
    assert spy.acked == []
