"""Integration test: real pinned Ory Keto v26.2.0 serving `management` `rooms` reads."""

from __future__ import annotations

import functools
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest

from nora.app.api import build_public_door
from nora.app.documents_service import room_label
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier, room_handle
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.resource_registry import room_address, unit_address
from nora.domain.rollup import room_key
from nora.infra.ory.keto import KetoClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, KetoGrantStore, rooms_route
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.managed_ory import _docker, ory_stack

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)

GUILD_ID = "100000000000000901"
DISC_CHAN_ID = "chan-disc-1"
DISC_PRIMARY = f"{GUILD_ID}/{DISC_CHAN_ID}"

TOKEN_A = "synthetic-keto-rooms-token-a"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}


_WHEN_RE = re.compile(rb'"when":\s*"[^"]*"')
_TRACE_RE = re.compile(rb'"trace":\s*(?:"[^"]*"|null)')


def _mask_volatile_bytes(raw: bytes) -> bytes:
    return _TRACE_RE.sub(b'"trace":"<masked>"', _WHEN_RE.sub(b'"when":"<masked>"', raw))


def _load_test_policy(tmp_path: Path) -> Any:
    policy_path = tmp_path / "policy.toml"
    policy_path.write_text(
        'default = "deny"\n\n'
        '[dm]\npersons = ["alice"]\n\n'
        '[units.family]\nworkspace = "home"\nprimary = true\n\n'
        '[units.work]\nworkspace = "home"\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-room-a"\n'
        'also_ids = ["sig-room-a-alt"]\nlabel = "Family Chat"\nunit = "family"\n'
        'persons = ["alice"]\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-room-b"\n'
        'label = "Denied Room"\nunit = "family"\npersons = ["alice"]\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-room-open"\n'
        'label = "Open Lounge"\nunit = "work"\npersons = "*"\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-room-work"\n'
        'label = "Work Only"\nunit = "work"\npersons = ["bob"]\n\n'
        f'[[conversations]]\nplatform = "discord"\nguild = "{GUILD_ID}"\n'
        'label = "Family Guild"\nunit = "family"\npersons = ["alice"]\n',
        encoding="utf-8",
    )
    directory = StaticChannelDirectory({GUILD_ID: {DISC_CHAN_ID: "Guild Hall"}})
    return load_policy(policy_path, channels=directory)


async def _assert_rooms_responses(http: aiohttp.ClientSession, base: str) -> None:
    handle_a = room_handle(room_key("signal", "sig-room-a"))
    handle_b = room_handle(room_key("signal", "sig-room-b"))
    handle_open = room_handle(room_key("signal", "sig-room-open"))
    handle_work = room_handle(room_key("signal", "sig-room-work"))
    handle_disc = room_handle(room_key("discord", DISC_PRIMARY))

    async with http.get(f"{base}/v1/management/rooms", headers=HEADERS_A) as resp:
        assert resp.status == 200
        raw = await resp.text()
        for secret in (
            "sig-room-a", "sig-room-a-alt", "sig-room-b",
            "sig-room-open", "sig-room-work", GUILD_ID, DISC_CHAN_ID,
        ):
            assert secret not in raw
        body = json.loads(raw)
        assert body["outcome"] == "ok"
        assert body["scope"] == {"kind": "self"}
        assert body["payload"]["complete"] is True
        assert body["payload"]["next_cursor"] is None
        items = body["payload"]["items"]
        assert len(items) == 3
        assert {item["id"]: item for item in items} == {
            handle_a: {
                "id": handle_a, "name": "Family Chat", "platform": "signal", "unit": "family",
                "unit_name": "Family",
                "unit_primary": True,
            },
            handle_disc: {
                "id": handle_disc, "name": "Guild Hall", "platform": "discord", "unit": "family",
                "unit_name": "Family",
                "unit_primary": True,
            },
            handle_open: {
                "id": handle_open, "name": "Open Lounge", "platform": "signal", "unit": "work",
                "unit_name": "Work",
                "unit_primary": False,
            },
        }

    async with http.get(f"{base}/v1/management/rooms/{handle_disc}", headers=HEADERS_A) as r_disc:
        assert r_disc.status == 200
        disc_body = await r_disc.json()
        assert disc_body["outcome"] == "ok"
        assert disc_body["payload"] == {
            "id": handle_disc, "name": "Guild Hall", "platform": "discord", "unit": "family",
            "unit_name": "Family",
            "unit_primary": True,
        }

    invented = room_handle(room_key("signal", "invented-room"))
    async with http.get(f"{base}/v1/management/rooms/{invented}", headers=HEADERS_A) as r_inv:
        assert r_inv.status == 200
        raw_inv = await r_inv.read()
        inv_ct = r_inv.content_type
        b_inv = json.loads(raw_inv)
        assert b_inv["outcome"] == "nothing_found"
        assert b_inv["payload"] is None
    for forbidden in (handle_b, handle_work):
        async with http.get(f"{base}/v1/management/rooms/{forbidden}", headers=HEADERS_A) as r_forb:
            assert r_forb.status == 200
            assert r_forb.content_type == inv_ct
            raw_forb = await r_forb.read()
            assert _mask_volatile_bytes(raw_forb) == _mask_volatile_bytes(raw_inv)


async def test_management_rooms_on_real_keto_handles_inheritance_denies_discovery_and_outage(
    tmp_path: Path,
) -> None:
    policy = _load_test_policy(tmp_path)
    topology = FileTopologySource(policy)

    reg_addrs = {held.address for held in policy.registry.registered() if not held.retired}
    assert ResourceAddress(ResourceKind.DIRECT_ROOM, "alice") in reg_addrs
    assert room_address("discord", DISC_PRIMARY) in reg_addrs
    convo_a = policy.conversation("signal", "sig-room-a-alt")
    assert convo_a is not None and convo_a.ids == frozenset({"sig-room-a", "sig-room-a-alt"})

    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()

    for person_id, name, phone in (
        ("alice", "Alice", "+15550108001"),
        ("bob", "Bob", "+15550108002"),
    ):
        assert (
            await bindings.register(
                person=ManagedPerson(
                    person_id=person_id, lifecycle=PersonLifecycle.ACTIVE, display_name=name,
                ),
                account=ManagedAccount(
                    account_id=str(uuid4()),
                    person_id=person_id,
                    platform="signal",
                    identifiers=frozenset({Identifier("signal", "phone", phone)}),
                    state=AccountState.BOUND,
                ),
            )
        ).status is OutcomeStatus.COMPLETE

    sessions.mint(
        TOKEN_A,
        PersonSession(
            session_id="sess-alice",
            external_id="alice",
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )

    with ory_stack() as stack:
        async with aiohttp.ClientSession() as http:
            keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
            authority = AuthorityService(bindings, statements, KetoGrantStore(keto), topology)

            out = await statements.change(
                add=(
                    Statement(
                        Identity("alice"), Action.VIEW,
                        unit_address("family"), Effect.ALLOW, authored(),
                    ),
                    Statement(
                        Identity("alice"), Action.VIEW,
                        room_address("signal", "sig-room-b"), Effect.DENY, authored(),
                    ),
                    Statement(
                        ANYONE, Action.VIEW,
                        room_address("signal", "sig-room-open"), Effect.ALLOW, authored(),
                    ),
                    Statement(
                        Identity("bob"), Action.VIEW,
                        room_address("signal", "sig-room-work"), Effect.ALLOW, authored(),
                    ),
                    Statement(
                        Identity("alice"), Action.DIRECT,
                        unit_address("family"), Effect.ALLOW, authored(),
                    ),
                ),
                operation_id="op-seed-mgmt-rooms",
            )
            assert out.status is OutcomeStatus.COMPLETE
            assert (await authority.publish()).status is OutcomeStatus.COMPLETE

            door = build_public_door(
                routes=(
                    rooms_route(
                        bindings=bindings,
                        topology=topology,
                        authority=authority,
                        room_label=functools.partial(room_label, policy),
                        clock=lambda: NOW,
                    ),
                ),
                metrics=Metrics(),
                bindings=bindings,
                sessions=sessions,
            )
            runner = await serve(door, 0, host="127.0.0.1")
            try:
                base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                await _assert_rooms_responses(http, base)

                handle_a = room_handle(room_key("signal", "sig-room-a"))
                _docker("stop", stack.containers[0])
                for path in ("/v1/management/rooms", f"/v1/management/rooms/{handle_a}"):
                    async with http.get(f"{base}{path}", headers=HEADERS_A) as r503:
                        assert r503.status == 503, path
                        b503 = await r503.json()
                        assert b503["outcome"] == "unavailable"
                        assert b503["payload"] is None
            finally:
                await runner.cleanup()
