"""Web tests for self-scoped `management` reads: `identities`, `accounts` and `rooms`."""

from __future__ import annotations

import functools
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
from nora.app.documents_service import room_label
from nora.domain.access_contract import (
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
    room_scope_id,
)
from nora.domain.resource_registry import room_address, space_address
from nora.domain.rollup import room_key
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, accounts_route, identities_route, rooms_route
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing import FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)

TOKEN_A = "synthetic-mgmt-read-token-a"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-mgmt-read-token-b"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


_WHEN_RE = re.compile(rb'"when":\s*"[^"]*"')
_TRACE_RE = re.compile(rb'"trace":\s*(?:"[^"]*"|null)')


def _mask_volatile_bytes(raw: bytes) -> bytes:
    return _TRACE_RE.sub(b'"trace":"<masked>"', _WHEN_RE.sub(b'"when":"<masked>"', raw))


def _mint(sessions: FakeSessionAuthority, *, token: str, person_id: str) -> None:
    sessions.mint(
        token,
        PersonSession(
            session_id=f"sess-{person_id}",
            external_id=person_id,
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )


async def _register_signal(
    bindings: FakeBindingStore,
    *,
    person_id: str,
    phone: str,
    display_name: str | None = None,
) -> str:
    acct_id = str(uuid4())
    await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
            display_name=display_name or person_id,
        ),
        account=ManagedAccount(
            account_id=acct_id,
            person_id=person_id,
            platform="signal",
            identifiers=frozenset({Identifier("signal", "phone", phone)}),
            state=AccountState.BOUND,
        ),
    )
    return acct_id


async def _publish(
    statements: FakeStatementRecord,
    authority: AuthorityService,
    *add: Statement,
) -> None:
    out = await statements.change(add=add, operation_id=f"op-{uuid4().hex[:8]}")
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE


async def _seed_two_people_world(
    shares_location: Any = None,
) -> tuple[Any, str, str, str, tuple[str, str], tuple[str, str]]:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()

    room_a = ("signal", "sig-conv-alpha")
    room_b = ("signal", "sig-conv-beta")
    topology = FakeTopologySource(
        rooms={
            room_scope_id(*room_a): ("family", False),
            room_scope_id(*room_b): ("family", False),
        },
        units={"family": "home"},
        workspaces={"home"},
    )
    authority = AuthorityService(bindings, statements, grants, topology)

    acct_a1, acct_a2, acct_b1 = str(uuid4()), str(uuid4()), str(uuid4())
    for person_id, name, acct_id, platform, idents, label in (
        (
            "alice", "Alice", acct_a1, "signal",
            frozenset({
                Identifier("signal", "phone", "+15550101234"),
                Identifier("signal", "uuid", str(uuid4())),
            }),
            "Work phone",
        ),
        (
            "alice", "Alice", acct_a2, "discord",
            frozenset({Identifier("discord", "user_id", "900000000000000001")}),
            None,
        ),
        (
            "bob", "Bob", acct_b1, "signal",
            frozenset({Identifier("signal", "phone", "+15550105678")}),
            "Bob phone",
        ),
    ):
        await bindings.register(
            person=ManagedPerson(
                person_id=person_id, lifecycle=PersonLifecycle.ACTIVE, display_name=name,
            ),
            account=ManagedAccount(
                account_id=acct_id, person_id=person_id, platform=platform,
                identifiers=idents, state=AccountState.BOUND, label=label,
            ),
        )
    _mint(sessions, token=TOKEN_A, person_id="alice")
    _mint(sessions, token=TOKEN_B, person_id="bob")
    await _publish(
        statements,
        authority,
        Statement(
            Identity("alice"), Action.VIEW,
            ResourceAddress(ResourceKind.GROUP_ROOM, "signal/sig-conv-alpha"),
            Effect.ALLOW, authored(),
        ),
        Statement(
            Identity("bob"), Action.VIEW,
            ResourceAddress(ResourceKind.GROUP_ROOM, "signal/sig-conv-beta"),
            Effect.ALLOW, authored(),
        ),
    )

    labels = {room_a: "North", room_b: "South"}
    app = build_public_door(
        routes=(
            identities_route(bindings=bindings, clock=lambda: NOW),
            accounts_route(bindings=bindings, clock=lambda: NOW),
            rooms_route(
                bindings=bindings,
                topology=topology,
                authority=authority,
                room_label=lambda p, c: labels.get((p, c), ""),
                shares_location=shares_location,
                clock=lambda: NOW,
            ),
        ),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    return app, acct_a1, acct_a2, acct_b1, room_a, room_b


async def test_two_people_read_own_identity_accounts_rooms_and_not_found_matches_unknown(
    aiohttp_client: Any,
) -> None:
    app, acct_a1, acct_a2, acct_b1, room_a, room_b = await _seed_two_people_world()
    client = await aiohttp_client(app)

    id_list = await (await client.get("/v1/management/identities", headers=HEADERS_A)).json()
    assert id_list["outcome"] == "ok"
    assert id_list["scope"] == {"kind": "self"}
    assert id_list["payload"]["complete"] is True
    assert id_list["payload"]["next_cursor"] is None
    alice = {"id": "alice", "display_name": "Alice", "recognition": None}  # not wired: null
    assert id_list["payload"]["items"] == [alice]

    id_item = await (await client.get("/v1/management/identities/alice", headers=HEADERS_A)).json()
    assert id_item["outcome"] == "ok"
    assert id_item["payload"] == alice

    bob_list = await (await client.get("/v1/management/identities", headers=HEADERS_B)).json()
    assert bob_list["payload"]["items"] == [{**alice, "id": "bob", "display_name": "Bob"}]

    acct_resp = await client.get("/v1/management/accounts", headers=HEADERS_A)
    assert acct_resp.status == 200
    acct_body = await acct_resp.json()
    assert acct_body["outcome"] == "ok"
    assert acct_body["scope"] == {"kind": "self"}
    assert acct_body["payload"]["items"] == [
        {"id": acct_a2, "platform": "discord", "label": None},
        {"id": acct_a1, "platform": "signal", "label": "Work phone"},
    ]
    for item in acct_body["payload"]["items"]:
        assert set(item) == {"id", "platform", "label"}

    acct_one = await (
        await client.get(f"/v1/management/accounts/{acct_a1}", headers=HEADERS_A)
    ).json()
    assert acct_one["outcome"] == "ok"
    assert acct_one["payload"] == {"id": acct_a1, "platform": "signal", "label": "Work phone"}

    bob_accts = await (await client.get("/v1/management/accounts", headers=HEADERS_B)).json()
    assert bob_accts["payload"]["items"] == [
        {"id": acct_b1, "platform": "signal", "label": "Bob phone"},
    ]

    handle_a = room_handle(room_key(*room_a))
    handle_b = room_handle(room_key(*room_b))
    invented_room = room_handle(room_key("signal", "never-existed"))

    alice_rooms = await (await client.get("/v1/management/rooms", headers=HEADERS_A)).json()
    assert alice_rooms["payload"]["items"] == [
        {"id": handle_a, "name": "North", "platform": "signal", "unit": "family",
         "shares_location": None},
    ]
    alice_room_one = await (
        await client.get(f"/v1/management/rooms/{handle_a}", headers=HEADERS_A)
    ).json()
    assert alice_room_one["outcome"] == "ok"
    assert alice_room_one["payload"] == {
        "id": handle_a, "name": "North", "platform": "signal", "unit": "family",
        "shares_location": None,
    }

    for hdrs, not_yours, unknown in (
        (HEADERS_A, "/v1/management/identities/bob", "/v1/management/identities/no-such-person"),
        (HEADERS_B, "/v1/management/identities/alice", "/v1/management/identities/no-such-person"),
        (HEADERS_A, f"/v1/management/accounts/{acct_b1}", f"/v1/management/accounts/{uuid4()}"),
        (HEADERS_B, f"/v1/management/accounts/{acct_a1}", f"/v1/management/accounts/{uuid4()}"),
        (HEADERS_A, f"/v1/management/rooms/{handle_b}", f"/v1/management/rooms/{invented_room}"),
        (HEADERS_A, f"/v1/management/rooms/{room_a[1]}", f"/v1/management/rooms/{invented_room}"),
    ):
        r1 = await client.get(not_yours, headers=hdrs)
        r2 = await client.get(unknown, headers=hdrs)
        assert r1.status == r2.status == 200
        assert r1.content_type == r2.content_type
        raw1, raw2 = await r1.read(), await r2.read()
        b1 = json.loads(raw1)
        assert b1["outcome"] == "nothing_found"
        assert b1["payload"] is None
        assert _mask_volatile_bytes(raw1) == _mask_volatile_bytes(raw2)


class _RacyBindingStore(FakeBindingStore):
    """Injects mid-read revocation, reassignment or caller suspension on `record_for`."""

    revoke_target: Identifier | None = None
    reassign_target: Identifier | None = None
    suspend_person: str | None = None

    async def record_for(self, *, account: Identifier) -> ManagedAccount | None:
        if self.revoke_target == account:
            self.revoke_target = None
            await self.revoke_binding(account=account)
        if self.reassign_target == account:
            self.reassign_target = None
            held = await super().record_for(account=account)
            if held is not None:
                return ManagedAccount(
                    account_id=held.account_id,
                    person_id="someone-else",
                    platform=held.platform,
                    identifiers=held.identifiers,
                    state=AccountState.BOUND,
                    label=held.label,
                    revision=held.revision + 1,
                )
        result = await super().record_for(account=account)
        if self.suspend_person is not None:
            victim, self.suspend_person = self.suspend_person, None
            await self.set_lifecycle(person_id=victim, lifecycle=PersonLifecycle.SUSPENDED)
        return result


async def test_revoked_account_between_reads_is_left_out_and_suspended_caller_is_unavailable(
    aiohttp_client: Any,
) -> None:
    bindings = _RacyBindingStore()
    sessions = FakeSessionAuthority()

    ident_keep = Identifier("signal", "phone", "+15550102001")
    ident_drop = Identifier("discord", "user_id", "900000000000000022")
    acct_keep = str(uuid4())
    acct_drop = str(uuid4())
    for acct_id, platform, ident, label in (
        (acct_keep, "signal", ident_keep, "Keep"),
        (acct_drop, "discord", ident_drop, "Drop"),
    ):
        await bindings.register(
            person=ManagedPerson(
                person_id="alice", lifecycle=PersonLifecycle.ACTIVE, display_name="Alice",
            ),
            account=ManagedAccount(
                account_id=acct_id,
                person_id="alice",
                platform=platform,
                identifiers=frozenset({ident}),
                state=AccountState.BOUND,
                label=label,
            ),
        )
    _mint(sessions, token=TOKEN_A, person_id="alice")

    app = build_public_door(
        routes=(
            identities_route(bindings=bindings, clock=lambda: NOW),
            accounts_route(bindings=bindings, clock=lambda: NOW),
        ),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    client = await aiohttp_client(app)

    # Positive control: both accounts appear before any race.
    pos = await (await client.get("/v1/management/accounts", headers=HEADERS_A)).json()
    assert {item["id"] for item in pos["payload"]["items"]} == {acct_keep, acct_drop}

    # Account reassigned to another person mid-read is left out.
    bindings.reassign_target = ident_drop
    reassigned = await (await client.get("/v1/management/accounts", headers=HEADERS_A)).json()
    assert [item["id"] for item in reassigned["payload"]["items"]] == [acct_keep]

    # Account revoked between accounts_for and record_for is left out.
    bindings.revoke_target = ident_drop
    revoked = await (await client.get("/v1/management/accounts", headers=HEADERS_A)).json()
    assert [item["id"] for item in revoked["payload"]["items"]] == [acct_keep]

    # Caller suspended during the accounts read is unavailable (503), never the old list.
    for path in ("/v1/management/accounts", f"/v1/management/accounts/{acct_keep}"):
        await bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.ACTIVE)
        bindings.suspend_person = "alice"
        resp = await client.get(path, headers=HEADERS_A)
        assert resp.status == 503, path
        body = await resp.json()
        assert body["outcome"] == "unavailable"
        assert body["payload"] is None
        assert acct_keep not in json.dumps(body)


async def test_merge_or_suspension_during_rooms_read_is_unavailable_and_discloses_nothing(
    aiohttp_client: Any,
) -> None:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    room_a, room_b = ("signal", "room-merge-a"), ("signal", "room-merge-b")
    handle_a, handle_b = room_handle(room_key(*room_a)), room_handle(room_key(*room_b))

    class _MergeOnRegistry(FakeTopologySource):
        merge: tuple[str, str] | None = None

        async def registry(self) -> Any:
            if self.merge is not None:
                (former, survivor), self.merge = self.merge, None
                assert (
                    await bindings.consolidate(survivor=survivor, former=former)
                ).status is OutcomeStatus.COMPLETE
            return await super().registry()

    class _SuspendOnAsk(FakeGrantStore):
        suspend: str | None = None

        async def ask(self, questions: Any, registry: Any) -> Any:
            if self.suspend is not None:
                victim, self.suspend = self.suspend, None
                await bindings.set_lifecycle(person_id=victim, lifecycle=PersonLifecycle.SUSPENDED)
            return await super().ask(questions, registry)

    topology = _MergeOnRegistry(
        rooms={
            room_scope_id(*room_a): ("family", False),
            room_scope_id(*room_b): ("family", False),
        },
        units={"family": "home"},
        workspaces={"home"},
    )
    grants = _SuspendOnAsk()
    authority = AuthorityService(bindings, statements, grants, topology)
    for pid, phone in (("alice", "+15550106001"), ("bob", "+15550106002")):
        await _register_signal(bindings, person_id=pid, phone=phone)
    _mint(sessions, token=TOKEN_A, person_id="alice")
    await _publish(
        statements, authority,
        Statement(Identity("alice"), Action.VIEW, room_address(*room_a), Effect.ALLOW, authored()),
        Statement(Identity("bob"), Action.VIEW, room_address(*room_b), Effect.ALLOW, authored()),
    )
    app = build_public_door(
        routes=(
            rooms_route(
                bindings=bindings, topology=topology, authority=authority,
                room_label=lambda _p, _c: "Room", clock=lambda: NOW,
            ),
        ),
        metrics=Metrics(), bindings=bindings, sessions=sessions,
    )
    client = await aiohttp_client(app)

    # Positive control: Alice reads only room A.
    pos = await (await client.get("/v1/management/rooms", headers=HEADERS_A)).json()
    assert [item["id"] for item in pos["payload"]["items"]] == [handle_a]

    # Suspension during grants.ask never releases Alice's rooms.
    for path in ("/v1/management/rooms", f"/v1/management/rooms/{handle_a}"):
        await bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.ACTIVE)
        grants.suspend = "alice"
        resp = await client.get(path, headers=HEADERS_A)
        assert resp.status == 503, path
        raw = await resp.text()
        assert json.loads(raw)["outcome"] == "unavailable" and handle_a not in raw

    # Merging Alice into Bob after auth never discloses Bob's rooms.
    await bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.ACTIVE)
    topology.merge = ("alice", "bob")
    merged_resp = await client.get("/v1/management/rooms", headers=HEADERS_A)
    assert merged_resp.status == 503
    merged_raw = await merged_resp.text()
    assert json.loads(merged_raw)["outcome"] == "unavailable"
    assert handle_b not in merged_raw


@pytest.mark.parametrize("shares", [True, False, None])
async def test_a_room_says_whether_it_takes_a_place_and_an_unread_answer_is_partial_not_no(
    aiohttp_client: Any, shares: bool | None,
) -> None:
    async def _shares(person: str, rooms: Any) -> dict[tuple[str, str], bool | None]:
        assert person == "alice"
        return dict.fromkeys(rooms, shares)

    app, *_, room_a, _room_b = await _seed_two_people_world(_shares)
    client = await aiohttp_client(app)
    path = "/v1/management/rooms"
    listed = await (await client.get(path, headers=HEADERS_A)).json()
    one = await (
        await client.get(f"{path}/{room_handle(room_key(*room_a))}", headers=HEADERS_A)
    ).json()
    assert [item["shares_location"] for item in listed["payload"]["items"]] == [shares]
    assert one["payload"]["shares_location"] is shares
    failed = ["presence.places"] if shares is None else []
    for body in (listed, one):
        assert body["outcome"] == "ok"
        assert (body["from"]["complete"], body["from"]["failed"]) == (not failed, failed)


async def test_discovery_failure_makes_rooms_read_unavailable_and_empty_label_is_omitted(
    aiohttp_client: Any,
    tmp_path: Path,
) -> None:
    guild_id = "100000000000000777"
    policy_path = tmp_path / "policy.toml"
    policy_path.write_text(
        'default = "deny"\n\n'
        '[units.family]\nworkspace = "home"\nprimary = true\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-declared"\n'
        'label = "Kitchen"\nunit = "family"\npersons = ["alice"]\n\n'
        '[[conversations]]\nplatform = "discord"\n'
        f'guild = "{guild_id}"\nlabel = "Guild Space"\nunit = "family"\npersons = ["alice"]\n',
        encoding="utf-8",
    )
    fail_all = False
    fail_on_call: int | None = None
    calls = 0

    class _SwitchableDirectory(StaticChannelDirectory):
        def guild_channels(self, *, guild_id: str) -> Any:
            nonlocal calls
            calls += 1
            if fail_all or (fail_on_call is not None and calls == fail_on_call):
                return None
            return super().guild_channels(guild_id=guild_id)

    directory = _SwitchableDirectory({guild_id: {"chan-1": "Discovered Hall"}})
    policy = load_policy(policy_path, channels=directory)
    topology = FileTopologySource(policy)

    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    authority = AuthorityService(bindings, statements, grants, topology)

    await _register_signal(bindings, person_id="alice", phone="+15550103333", display_name="Alice")
    _mint(sessions, token=TOKEN_A, person_id="alice")
    await _publish(
        statements,
        authority,
        Statement(
            Identity("alice"), Action.VIEW,
            room_address("signal", "sig-declared"), Effect.ALLOW, authored(),
        ),
        Statement(
            Identity("alice"), Action.VIEW,
            space_address("discord", guild_id), Effect.ALLOW, authored(),
        ),
    )

    def _label(platform: str, cid: str) -> str:
        if (platform, cid) == ("signal", "sig-declared"):
            return ""
        return room_label(policy, platform, cid)

    app = build_public_door(
        routes=(
            rooms_route(
                bindings=bindings, topology=topology, authority=authority,
                room_label=_label, clock=lambda: NOW,
            ),
        ),
        metrics=Metrics(), bindings=bindings, sessions=sessions,
    )
    client = await aiohttp_client(app)

    ok_resp = await client.get("/v1/management/rooms", headers=HEADERS_A)
    assert ok_resp.status == 200
    ok_body = await ok_resp.json()
    declared_handle = room_handle(room_key("signal", "sig-declared"))
    discovered_handle = room_handle(room_key("discord", f"{guild_id}/chan-1"))
    by_id = {item["id"]: item for item in ok_body["payload"]["items"]}
    assert "name" not in by_id[declared_handle]
    assert by_id == {
        declared_handle: {"id": declared_handle, "platform": "signal", "unit": "family",
                          "shares_location": None},
        discovered_handle: {
            "id": discovered_handle, "name": "Discovered Hall",
            "platform": "discord", "unit": "family", "shares_location": None,
        },
    }
    item_resp = await client.get(f"/v1/management/rooms/{declared_handle}", headers=HEADERS_A)
    assert "name" not in (await item_resp.json())["payload"]

    # Transient mid-request failure (fail on call 2, recover on calls 3+) still answers 503.
    calls = 0
    fail_on_call = 2
    transient = await client.get("/v1/management/rooms", headers=HEADERS_A)
    assert transient.status == 503
    assert (await transient.json())["outcome"] == "unavailable"
    assert calls >= 3 and policy.registry.discovery_complete

    # Recovery after transient failure serves 200 again; sustained outage serves 503.
    fail_on_call = None
    assert (await client.get("/v1/management/rooms", headers=HEADERS_A)).status == 200
    fail_all = True
    for path in ("/v1/management/rooms", f"/v1/management/rooms/{declared_handle}"):
        down = await client.get(path, headers=HEADERS_A)
        assert down.status == 503, path
        assert (await down.json())["outcome"] == "unavailable"


async def _seed_planted_world(
    tmp_path: Path,
    *,
    planted_phone: str,
    planted_uuid: str,
    planted_guild: str,
    planted_conv: str,
    metrics: Metrics,
) -> tuple[Any, FakeGrantStore, Any, str]:
    policy_path = tmp_path / "policy.toml"
    policy_path.write_text(
        'default = "deny"\n\n'
        '[units.family]\nworkspace = "home"\nprimary = true\n\n'
        f'[[conversations]]\nplatform = "signal"\nid = "{planted_conv}"\n'
        'label = "Living Room"\nunit = "family"\npersons = ["alice"]\n\n'
        f'[[conversations]]\nplatform = "discord"\nguild = "{planted_guild}"\n'
        'label = "Server"\nunit = "family"\npersons = ["alice"]\n',
        encoding="utf-8",
    )

    class _FaultyDirectory(StaticChannelDirectory):
        boom = False

        def guild_channels(self, *, guild_id: str) -> Any:
            if self.boom:
                raise OSError("directory unavailable")
            return super().guild_channels(guild_id=guild_id)

    directory = _FaultyDirectory({planted_guild: {"chan-canary-9482": "Lounge"}})
    policy = load_policy(policy_path, channels=directory)
    topology = FileTopologySource(policy)

    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    authority = AuthorityService(bindings, statements, grants, topology)

    acct_id = str(uuid4())
    await bindings.register(
        person=ManagedPerson(
            person_id="alice", lifecycle=PersonLifecycle.ACTIVE, display_name="Alice",
        ),
        account=ManagedAccount(
            account_id=acct_id,
            person_id="alice",
            platform="signal",
            identifiers=frozenset({
                Identifier("signal", "phone", planted_phone),
                Identifier("signal", "uuid", planted_uuid),
            }),
            state=AccountState.BOUND,
            label="Primary",
        ),
    )
    _mint(sessions, token=TOKEN_A, person_id="alice")
    await _publish(
        statements,
        authority,
        Statement(
            Identity("alice"), Action.VIEW,
            room_address("signal", planted_conv), Effect.ALLOW, authored(),
        ),
        Statement(
            Identity("alice"), Action.VIEW,
            space_address("discord", planted_guild), Effect.ALLOW, authored(),
        ),
    )
    app = build_public_door(
        routes=public_routes(
            bindings=bindings,
            sessions=sessions,
            documents=FakeDocumentStore(),
            topology=topology,
            authority=authority,
            room_label=functools.partial(room_label, policy),
        ),
        metrics=metrics,
        bindings=bindings,
        sessions=sessions,
    )
    return app, grants, directory, acct_id


async def test_planted_identifiers_never_appear_in_answers_logs_metrics_or_traces(
    aiohttp_client: Any,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    planted_phone = "+15550109482"
    planted_uuid = str(uuid4())
    planted_guild = "100000000000094821"
    planted_conv = "conv-secret-canary-9482"

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    metrics = Metrics()
    try:
        app, grants, directory, acct_id = await _seed_planted_world(
            tmp_path,
            planted_phone=planted_phone,
            planted_uuid=planted_uuid,
            planted_guild=planted_guild,
            planted_conv=planted_conv,
            metrics=metrics,
        )
        client = await aiohttp_client(app)

        sig_handle = room_handle(room_key("signal", planted_conv))
        disc_handle = room_handle(room_key("discord", f"{planted_guild}/chan-canary-9482"))
        answers: list[str] = []
        with caplog.at_level(logging.DEBUG):
            for path in (
                "/v1/management/identities",
                "/v1/management/identities/alice",
                "/v1/management/identities/other",
                "/v1/management/accounts",
                f"/v1/management/accounts/{acct_id}",
                f"/v1/management/accounts/{uuid4()}",
                "/v1/management/rooms",
                f"/v1/management/rooms/{sig_handle}",
                f"/v1/management/rooms/{disc_handle}",
                "/v1/management/rooms/room:000000000000",
            ):
                resp = await client.get(path, headers=HEADERS_A)
                assert resp.status == 200, path
                answers.append(await resp.text())

            directory.boom = True
            dir_down = await client.get("/v1/management/rooms", headers=HEADERS_A)
            assert dir_down.status == 503
            answers.append(await dir_down.text())
            directory.boom = False

            grants.down = True
            down_resp = await client.get("/v1/management/rooms", headers=HEADERS_A)
            assert down_resp.status == 503
            answers.append(await down_resp.text())

        rendered_metrics = metrics.render()
        spans = exporter.get_finished_spans()
        assert spans, "positive control: tracing recorded spans"
        assert "nora_api_reads_total" in rendered_metrics
        assert "channel directory read unavailable" in caplog.text
        assert "OSError" in caplog.text
        spans_text = repr([
            (sp.name, dict(sp.attributes or {}), [ev.attributes for ev in sp.events])
            for sp in spans
        ])
        for secret in (planted_phone, planted_uuid, planted_guild, planted_conv):
            assert secret not in caplog.text
            assert secret not in rendered_metrics
            assert secret not in spans_text
            for answer in answers:
                assert secret not in answer
    finally:
        provider.shutdown()


async def test_contract_document_matches_router_for_management_reads(
    aiohttp_client: Any,
) -> None:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={"signal/r1": ("family", False)},
        units={"family": "home"},
        workspaces={"home"},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    await _register_signal(bindings, person_id="alice", phone="+15550104444", display_name="Alice")
    _mint(sessions, token=TOKEN_A, person_id="alice")

    full_app = build_public_door(
        routes=public_routes(
            bindings=bindings,
            sessions=sessions,
            documents=FakeDocumentStore(),
            topology=topology,
            authority=authority,
            room_label=lambda _p, _c: "Room One",
        ),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    full_client = await aiohttp_client(full_app)
    doc = await (await full_client.get("/v1/contract", headers=HEADERS_A)).json()
    router_pairs = {
        (route.method.lower(), route.resource.canonical)
        for route in full_app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    doc_pairs = {
        (method.lower(), path)
        for path, methods in doc["paths"].items()
        for method in methods
    }
    assert doc_pairs == router_pairs
    for expected in (
        ("get", "/v1/management/identities"),
        ("get", "/v1/management/identities/{id}"),
        ("get", "/v1/management/accounts"),
        ("get", "/v1/management/accounts/{id}"),
        ("get", "/v1/management/rooms"),
        ("get", "/v1/management/rooms/{id}"),
    ):
        assert expected in doc_pairs

    # Without topology/authority/room_label: identities and accounts are still served, not rooms.
    minimal_app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    minimal_client = await aiohttp_client(minimal_app)
    minimal_doc = await (await minimal_client.get("/v1/contract", headers=HEADERS_A)).json()
    minimal_router = {
        (route.method.lower(), route.resource.canonical)
        for route in minimal_app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    minimal_doc_pairs = {
        (method.lower(), path)
        for path, methods in minimal_doc["paths"].items()
        for method in methods
    }
    assert minimal_doc_pairs == minimal_router
    assert ("get", "/v1/management/identities") in minimal_doc_pairs
    assert ("get", "/v1/management/accounts") in minimal_doc_pairs
    assert ("get", "/v1/management/rooms") not in minimal_doc_pairs
