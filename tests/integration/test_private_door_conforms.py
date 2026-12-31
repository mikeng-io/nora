"""Nora's own private door, over a real Postgres, is held to the one suite every server of her API
is held to, with the document that is committed for it."""

from __future__ import annotations

import itertools
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from nora.access import IdentityAccess
from nora.app.api import build_private_door, private_operations, private_routes
from nora.app.operator_door import operator_parts
from nora.calls.adapters.pass_line import closed_route
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import BRIDGE_WORK
from nora.infra.voice.http_controller import VoiceControllerClient
from nora.infra.voice.hub import VoiceControllerHub
from nora.obs.metrics import Metrics
from nora.people.wire import file_services
from nora.persons import Persons
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.registry import AdapterRegistry
from nora.policy import Policy
from nora.testing import FakeRecordStore
from nora.voice import wire
from nora.voice.adapters.player import controller_events
from nora.web.v1.services import Services, issue_service_credential
from scripts.api_contract import PARTS
from tests.web.api_conformance import Narrow, Sample, Server, examine, said

pytestmark = pytest.mark.integration

PLATFORM, ACCOUNT, ROOM = "discord", "example-account", "100/200"
SERVER = "100"
CREDENTIAL, RECOGNISER = issue_service_credential()
OTHER_CREDENTIAL, OTHER_RECOGNISER = issue_service_credential()
NARROW_CREDENTIAL, NARROW_RECOGNISER = issue_service_credential()
OPERATOR = "generated-operator-token"
BRIDGE = ServiceRegistration(
    name="example-bridge",
    contracts=frozenset({ContractName.INTAKE, ContractName.VOICE, ContractName.SYSTEM}),
    collections=frozenset({"system.own-credentials"}),
    kinds=frozenset({"intake.event", "intake.woken_utterance", "voice.playback_event"}),
    sources=frozenset({PLATFORM}),
    platform_account=f"{PLATFORM}:{ACCOUNT}")
OTHER = replace(BRIDGE, name="other-bridge", platform_account=f"{PLATFORM}:other-account")
#: Registered for the contract, and for none of its kinds.
NARROW = ServiceRegistration(name="narrow", contracts=BRIDGE.contracts - {ContractName.SYSTEM})
_ordinal = itertools.count(1000)


def _event() -> dict[str, Any]:
    """One captured message, new each time, as its bridge hands it over."""
    at = next(_ordinal)
    source = canonical_source_key(PLATFORM, ACCOUNT, ROOM, "message", str(at))
    envelope = Envelope(
        platform=PLATFORM, account_key=ACCOUNT, kind="message", source_key=source,
        event_id=event_id(source, key=b"generated-key", key_version=1), conversation_id=ROOM,
        conversation_type="group", sender_id="300", sender_name="Sender", sent_ms=at,
        received_ms=at, queued_ms=at, time_quality="upstream", admission_rev=1,
        message=message_to_dict(NormalizedMessage(
            platform=PLATFORM, conversation_id=ROOM, conversation_type="group", sender_id="300",
            sender_name="Sender", timestamp=at, body="hello", raw={}, message_id=str(at))))
    return {"id": envelope.event_id, "kind": "event", "envelope": envelope.to_fields()}


def _another_event(sent: dict[str, Any]) -> dict[str, Any]:
    """Another event under the identity of one that was sent."""
    other = _event()
    return {**other, "id": sent["id"], "envelope": {**other["envelope"], "event_id": sent["id"]}}


def _utterance() -> dict[str, Any]:
    return {"id": f"heard-{next(_ordinal)}", "kind": "woken_utterance", "subject": SERVER,
            "platform": PLATFORM, "voice_room": "500", "account": "300", "words": "hello",
            "heard_at": datetime.now(UTC).isoformat()}


def _played() -> dict[str, Any]:
    at = next(_ordinal)
    return {"id": f"played-{at}", "kind": "playback_event", "subject": SERVER, "number": at,
            "event": "speech_finished", "generation": "run-1"}


@asynccontextmanager
async def _kept(url: str) -> AsyncIterator[SqlBridgeStore]:
    store = SqlBridgeStore(create_async_engine(url))
    try:
        yield store
    finally:
        await store._engine.dispose()


async def test_the_private_door_keeps_every_rule_of_the_api(
    clean_pg_url: str, aiohttp_server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    example_config: Any,
) -> None:
    noted: list[int] = []
    monkeypatch.setattr(
        VoiceControllerHub, "note_event", lambda _hub, _server, number: noted.append(number))
    hub = VoiceControllerHub({SERVER: VoiceControllerClient("http://unused")})
    await hub.adopt_boot_voice_sessions(())  # Discord is there, and no connection is
    async with _kept(clean_pg_url) as store:
        async def _start() -> str:
            async def _not_inspected() -> None:
                return None

            async def _handed_on(_message: NormalizedMessage) -> None:
                raise AssertionError("over a bridge it is work, and nothing is handed on here")

            async def _none_set_aside() -> dict[str, Any]:
                return {}

            cfg = SimpleNamespace(platforms=SimpleNamespace(discord=SimpleNamespace(
                enabled=True, mode="bridge", account_key=ACCOUNT)))
            deps = SimpleNamespace(
                woken_utterances=wire.woken(cfg, store, _handed_on, {SERVER: ROOM}.get),
                voice_events=controller_events(
                    None, hub,
                    records=tmp_path / "voice-events.sqlite", source="nora"),
                registry=AdapterRegistry(adapters={}, identities={}),
                operator=operator_parts(
                    example_config, store._engine, policy=Policy(()),
                    access=IdentityAccess.for_files(Persons({}, {}), Policy(())),
                    services=file_services(Persons({}, {}), Policy(()))),
                record_store=FakeRecordStore(), doctrine_store=None, bridge_runtime=SimpleNamespace(
                    store=store, set_aside=_none_set_aside, inspect_queues=_not_inspected))
            server = await aiohttp_server(build_private_door(
                routes=private_routes(deps), operations=private_operations(deps),
                metrics=Metrics(), token=OPERATOR, line=closed_route(),
                services=Services([(BRIDGE, RECOGNISER), (OTHER, OTHER_RECOGNISER),
                                   (NARROW, NARROW_RECOGNISER)])))
            return str(server.make_url(""))

        async def _effects() -> int:
            async with store._engine.connect() as conn:
                return int((await conn.execute(
                    sa.select(sa.func.count()).select_from(BRIDGE_WORK))).scalar_one()) + len(noted)

        report = await examine(Server(
            address=await _start(), document=json.loads(PARTS["private-door"].read_text()),
            credentials={"service": CREDENTIAL, "operator": OPERATOR}, other=OTHER_CREDENTIAL,
            foreign=issue_service_credential()[0],
            operations={"intake.event": Sample(
                _event, _another_event,
                not_chosen="a bridge derives it from its own account's event"),
                "intake.woken_utterance": Sample(
                    _utterance, lambda sent: {**sent, "words": "something else"}),
                "voice.playback_event": Sample(
                    _played, lambda sent: {**sent, "generation": "run-2"})},
            narrow=Narrow(NARROW_CREDENTIAL), queries={"/v1/management/usage": {"days": 14}},
            effects=_effects, restart=_start))

    assert said(report) == []
    # An event and its record are one transaction, with nothing outside and nothing between; an
    # utterance is the same, and what a controller reported moves nothing without a player.
    by_nature = [f"{sent}: {left}" for sent in (
        "POST /v1/intake/operations event", "POST /v1/intake/operations woken_utterance",
        "POST /v1/voice/operations playback_event") for left in (
            "the suite cannot break the connection to the outside after the effect, so whether "
            "that is `uncertain` is not seen",
            "the suite cannot stop it during the effect, so whether the identity was written down "
            "first is not seen")]
    # There is one operator, so what they send has no second caller to be told apart from. The
    # operator door's own tests send these.
    operators = [f"POST /v1/management/operations {kind}: no sample of the operation" for kind in (
        "turn_on_feature", "turn_off_feature", "give_credential", "accept_account",
        "leave_connecting", "pause_connection", "resume_connection", "disconnect",
        "set_setting", "unset_setting", "set_price", "unset_price", "suspend")]
    empty = [f"GET /v1/management/{name}{left}" for name in ("configuration-changes", "passes")
             for left in (": it holds fewer than two, so its pages are not followed",
                          "/{id}: the list is empty, so nothing is read by its id")]
    assert sorted(report.unchecked) == sorted([
        *operators, *empty, "POST /v1/intake/operations correction: no sample of the operation",
        "GET /v1/graph/lessons: it needs a filter",
        "GET /v1/management/pass-counts: its filters are not tried: days",
        "GET /v1/management/passes: its filters are not tried: date, kind, outcome, unit",
        "GET /v1/management/usage: its filters are not tried: days, grouping, month, unit",
        # A line that is held open, which this suite does not speak on.
        "GET /v1/voice/live-passes: the suite has no check of `call`",
        "GET /v1/system/own-credentials: its filters are not tried: version",
        "GET /v1/system/queues/{id}: the list is empty, so nothing is read by its id",
        "POST /v1/intake/operations event: one identity from two callers: a bridge derives it "
        "from its own account's event", *by_nature])
