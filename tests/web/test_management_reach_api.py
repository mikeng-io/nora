"""Web tests for `management` `resources` and `statements`: an administrator sees the part of the
tree they manage and the statements standing there, and nothing tells them there is a rest."""

from __future__ import annotations

import functools
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
from nora.app.documents_service import room_label
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
    derived_from,
)
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.resource_registry import (
    INSTANCE,
    room_address,
    space_address,
    unit_address,
)
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_reads import FakeStatementReads
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
GUILD = "100000000000000777"
GUILD_B = "100000000000000888"
CHANNEL, SIBLING = "300000000000000001", "300000000000000002"
CHANNEL_B = "300000000000000009"
PHONE = "+15550107001"
SYNC_SERVICE = "roster-bridge"
ROSTER = "sync:" + json.dumps([SYNC_SERVICE, GUILD], separators=(",", ":"))
SERVICES = {SYNC_SERVICE: frozenset({"discord"})}
UNKNOWN = "unit:000000000000"

FAMILY, WORK = unit_address("family"), unit_address("work")
NORTH, SOUTH = room_address("signal", "sig-north"), room_address("signal", "sig-south")
DESK = room_address("signal", "sig-desk")
SPACE, SPACE_B = space_address("discord", GUILD), space_address("discord", GUILD_B)
HALL = room_address("discord", f"{GUILD}/{CHANNEL}")
SIDE = room_address("discord", f"{GUILD}/{SIBLING}")
DESK_TWO = room_address("discord", f"{GUILD_B}/{CHANNEL_B}")
TWIN = room_address("signal", GUILD)

#: How each resource is named in an answer: ids are read from answers, never computed here.
NAMES: Mapping[ResourceAddress, tuple[str, str | None]] = MappingProxyType({
    INSTANCE: ("instance", None), FAMILY: ("unit", "Family"), WORK: ("unit", "Work"),
    NORTH: ("room", "North"), SOUTH: ("room", "South"), DESK: ("room", "Desk"),
    SPACE: ("space", "Family Guild"), SPACE_B: ("space", "Work Guild"),
    HALL: ("room", "hall"), SIDE: ("room", "side"), DESK_TWO: ("room", "desk-two"),
    TWIN: ("room", "Twin"),
})

ADMINS = {
    "wsadmin": (INSTANCE, (Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE)),
    "unitadmin": (FAMILY, (Action.MANAGE_GRANTS,)),
    "unitdelegate": (FAMILY, (Action.DELEGATE,)),
    "spaceadmin": (SPACE, (Action.MANAGE_GRANTS, Action.DELEGATE)),
    "roomadmin": (HALL, (Action.MANAGE_GRANTS,)),
}
_VOLATILE = re.compile(rb'"(when|trace)":\s*(?:"[^"]*"|null)')

Get = Callable[[str, str], Awaitable[dict[str, Any]]]


def policy_text(*, other_unit: bool, second_space: bool, twin: bool = False) -> str:
    text = (
        'default = "deny"\n\n[dm]\npersons = ["alice"]\n\n'
        '[units.family]\nprimary = true\n\n'
        '[units.work]\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-north"\n'
        'also_ids = ["sig-north-other"]\nlabel = "North"\n'
        'unit = "family"\npersons = ["alice"]\ndescription = "the kitchen table"\n'
        'home_room = true\nproactive = true\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-south"\nlabel = "South"\n'
        'unit = "family"\npersons = ["alice"]\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-desk"\nlabel = "Desk"\n'
        'unit = "work"\npersons = ["alice"]\n\n'
        f'[[conversations]]\nplatform = "discord"\nguild = "{GUILD}"\n'
        'label = "Family Guild"\nunit = "family"\npersons = ["alice"]\n'
        'description = "the whole server"\n'
    )
    if second_space:
        text += (
            f'\n[[conversations]]\nplatform = "discord"\nguild = "{GUILD_B}"\n'
            'label = "Work Guild"\nunit = "work"\npersons = ["alice"]\n'
        )
    if twin:
        text += (
            f'\n[[conversations]]\nplatform = "signal"\nid = "{GUILD}"\nlabel = "Twin"\n'
            'unit = "family"\npersons = ["alice"]\n'
        )
    if other_unit:
        text += (
            '\n[units.other]\n\n'
            '[[conversations]]\nplatform = "signal"\nid = "sig-away"\nlabel = "Away"\n'
            'unit = "other"\npersons = ["alice"]\n'
        )
    return text


async def ids_of(get: Get) -> dict[ResourceAddress, str]:
    """Every id as the instance administrator's own answer gives it, found by kind and name."""
    items: list[dict[str, Any]] = []
    path = "/v1/management/resources?limit=50"
    while True:
        page = (await get(path, "wsadmin"))["payload"]
        items += page["items"]
        if page["next_cursor"] is None:
            break
        path = f"/v1/management/resources?limit=50&cursor={page['next_cursor']}"
    by_name = {(item["kind"], item.get("name")): item["id"] for item in items}
    return {address: by_name[named] for address, named in NAMES.items() if named in by_name}


class _Directory(StaticChannelDirectory):
    """A channel directory whose listing of one guild can fail, and whose channels can change."""

    def __init__(self, channels: dict[str, dict[str, str]]) -> None:
        super().__init__(channels)
        self.channels = channels
        self.failing: set[str] = set()
        #: Every listing from this call on fails: a listing that breaks during one read.
        self.fail_from: int | None = None
        self.calls = 0

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        self.calls += 1
        late = self.fail_from is not None and self.calls >= self.fail_from
        if guild_id in self.failing or late:
            raise RuntimeError("listing failed")
        return self.channels.get(guild_id)


class _CountingGrants(FakeGrantStore):
    """Counts the questions put to the grant store, and can lose one statement after the
    first of them is answered."""

    def __init__(self) -> None:
        super().__init__()
        self.asks = 0
        self.lose: Statement | None = None

    async def ask(self, questions: Any, registry: Any) -> Any:
        self.asks += 1
        answers = await super().ask(questions, registry)
        if self.lose is not None:
            lost, self.lose = self.lose, None
            self._statements = frozenset(
                s for s in self._statements if (s.subject, s.action, s.resource) != (
                    lost.subject, lost.action, lost.resource))
        return answers


@dataclass
class World:
    tmp: Path
    other_unit: bool = False
    second_space: bool = False
    sibling: bool = True
    twin: bool = False
    services: Mapping[str, frozenset[str]] = field(default_factory=lambda: SERVICES)
    bindings: FakeBindingStore = field(default_factory=FakeBindingStore)
    sessions: FakeSessionAuthority = field(default_factory=FakeSessionAuthority)
    statements: FakeStatementRecord = field(default_factory=FakeStatementRecord)
    grants: _CountingGrants = field(default_factory=_CountingGrants)
    proofs: FakeProofAuthority = field(default_factory=FakeProofAuthority)
    operations: list[str] = field(default_factory=list)
    metrics: Metrics = field(default_factory=Metrics)

    def __post_init__(self) -> None:
        guild = {CHANNEL: "hall", **({SIBLING: "side"} if self.sibling else {})}
        second = {GUILD_B: {CHANNEL_B: "desk-two"}} if self.second_space else {}
        self.directory = _Directory({GUILD: guild, **second})
        path = self.tmp / f"policy-{uuid4().hex[:6]}.toml"
        path.write_text(policy_text(
            other_unit=self.other_unit, second_space=self.second_space, twin=self.twin))
        self.policy = load_policy(path, channels=self.directory)
        self.topology = FileTopologySource(self.policy)
        self.authority = AuthorityService(
            self.bindings, self.statements, self.grants, self.topology)
        self.reads = FakeStatementReads(self.statements, self.bindings)

    async def person(self, person_id: str, name: str, ident: Identifier | None = None) -> None:
        await self.bindings.register(
            person=ManagedPerson(person_id, PersonLifecycle.ACTIVE, display_name=name),
            account=ManagedAccount(
                account_id=str(uuid4()), person_id=person_id, platform="signal",
                identifiers=frozenset({ident or Identifier("signal", "uuid", str(uuid4()))}),
                state=AccountState.BOUND,
            ),
        )
        self.sessions.mint(f"token-{person_id}", PersonSession(
            session_id=f"sess-{person_id}", external_id=person_id, authenticated_at=NOW,
            expires_at=NOW + timedelta(days=1), methods=("code",)))

    async def add(self, *added: Statement) -> None:
        await self._change(add=added)

    async def take(self, *taken: Statement) -> None:
        await self._change(release=taken)

    async def _change(self, **what: tuple[Statement, ...]) -> None:
        self.operations.append(f"op-{len(self.operations)}")
        out = await self.statements.change(**what, operation_id=self.operations[-1])
        assert out.status is OutcomeStatus.COMPLETE
        assert (await self.authority.publish()).status is OutcomeStatus.COMPLETE

    async def open_operation(self, kind: str, target: ResourceAddress, **snapshot: Any) -> None:
        """An authority operation journaled and left unfinished, on `target`, whose key here
        is also its scope id."""
        scope_kind = "room" if target.kind.value == "group_room" else target.kind.value
        self.operations.append(f"op-{uuid4().hex}")
        await self.bindings.record_operation(OperationRecord(
            self.operations[-1], kind, OperationJournalState.PENDING,
            MappingProxyType({"record": "done", "publish": "pending"}),
            snapshot=MappingProxyType({
                "kind": kind, "target_scope": {"kind": scope_kind, "id": target.key},
                **snapshot,
            }),
        ))

    def door(self) -> Any:
        routes = public_routes(
            bindings=self.bindings, sessions=self.sessions, topology=self.topology,
            authority=self.authority, statement_reads=self.reads, statements=self.statements,
            roster_services=self.services, room_label=functools.partial(room_label, self.policy),
        )
        return build_public_door(
            routes=routes, metrics=self.metrics, bindings=self.bindings, sessions=self.sessions)


def _allow(person: str, action: Action, resource: ResourceAddress) -> Statement:
    return Statement(Identity(person), action, resource, Effect.ALLOW, authored())


async def _seeded(tmp: Path, **variant: Any) -> World:
    world = World(tmp, **variant)
    for person in (*ADMINS, "viewer", "bob", "carol", "members"):
        await world.person(person, person.title())
    await world.person("alice", "Alice", Identifier("signal", "phone", PHONE))
    await world.add(
        *(_allow(p, a, where) for p, (where, actions) in ADMINS.items() for a in actions),
        _allow("wsadmin", Action.VIEW, INSTANCE), _allow("members", Action.MANAGE_MEMBERS, FAMILY),
        _allow("viewer", Action.SPEAK, INSTANCE), _allow("viewer", Action.VIEW, INSTANCE),
        _allow("alice", Action.DIRECT, FAMILY), _allow("bob", Action.VIEW, NORTH),
        _allow("bob", Action.VIEW, HALL),
        Statement(Identity("bob"), Action.VIEW, HALL, Effect.ALLOW, derived_from(ROSTER)),
        Statement(ANYONE, Action.SPEAK, HALL, Effect.ALLOW, authored()),
        Statement(Identity("carol"), Action.SPEAK, FAMILY, Effect.DENY, authored()),
    )
    return world


def _h(person: str) -> dict[str, str]:
    return {"Authorization": f"Bearer token-{person}"}


def _getter(client: Any) -> Get:
    async def get(path: str, person: str) -> dict[str, Any]:
        response = await client.get(path, headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body
    return get


async def _raw(client: Any, path: str, person: str) -> tuple[int, bytes]:
    response = await client.get(path, headers=_h(person))
    return response.status, _VOLATILE.sub(rb'"\1":"-"', await response.read())


async def _every_answer(client: Any, person: str, ids: list[str]) -> dict[str, tuple[int, bytes]]:
    """Every answer the caller can ask for about `ids`, with `when` and `trace` masked."""
    paths = ["/v1/management/resources"]
    for rid in ids:
        paths += [f"/v1/management/resources/{rid}", f"/v1/management/statements?resource={rid}"]
    return {path: await _raw(client, path, person) for path in paths}


def _statements(rid: str) -> str:
    return f"/v1/management/statements?resource={rid}"


def _subject(item: dict[str, Any]) -> str:
    return "anyone" if item["subject"] == "anyone" else str(item["subject"]["id"])


async def test_each_administrator_sees_exactly_their_part_and_their_actions(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    expected = {
        "wsadmin": {INSTANCE, FAMILY, WORK, NORTH, SOUTH, DESK, SPACE, HALL, SIDE},
        "unitadmin": {FAMILY, NORTH, SOUTH, SPACE, HALL, SIDE},
        "spaceadmin": {SPACE, HALL, SIDE},
        "roomadmin": {HALL},
    }
    assert set(rid) == expected["wsadmin"]
    for person, part in expected.items():
        body = await get("/v1/management/resources", person)
        assert body["outcome"] == "ok" and body["from"]["complete"] is True
        items = {item["id"]: item for item in body["payload"]["items"]}
        assert set(items) == {rid[a] for a in part}
        held = sorted(a.value for a in ADMINS[person][1])
        assert all(item["actions"] == held for item in items.values())
        top = rid[ADMINS[person][0]]
        assert items[top]["parent"] is None
        assert all(item["parent"] in items for key, item in items.items() if key != top)
    hall = (await get(f"/v1/management/resources/{rid[HALL]}", "roomadmin"))["payload"]
    assert hall == {
        "id": rid[HALL], "kind": "room", "name": "hall", "parent": None,
        "actions": ["manage_grants"], "platform": "discord", "origin": "discovered",
        "retired": False, "settings": {
            "ambient": False, "tools": [], "location_disclosure": False, "home_room": False,
            "proactive": False, "voice": False},
    }
    north = (await get(f"/v1/management/resources/{rid[NORTH]}", "unitadmin"))["payload"]
    assert north["settings"]["purpose"] == "the kitchen table"
    assert north["settings"]["home_room"] is True and north["parent"] == rid[FAMILY]
    space = (await get(f"/v1/management/resources/{rid[SPACE]}", "spaceadmin"))["payload"]
    assert space["listing"] == "complete" and "settings" not in space
    assert "primary" not in space and "primary" not in hall
    family = (await get(f"/v1/management/resources/{rid[FAMILY]}", "unitadmin"))["payload"]
    work = (await get(f"/v1/management/resources/{rid[WORK]}", "wsadmin"))["payload"]
    assert (family["primary"], work["primary"]) == (True, False)


async def test_a_room_has_the_id_and_name_the_rooms_list_gives_it(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    get = _getter(await aiohttp_client(world.door()))
    rooms = (await get("/v1/management/rooms", "wsadmin"))["payload"]["items"]
    reached = (await get("/v1/management/resources", "wsadmin"))["payload"]["items"]
    live_rooms = {
        item["id"]: item.get("name") for item in reached
        if item["kind"] == "room" and not item["retired"]
    }
    assert len(rooms) == 5
    assert {room["id"]: room.get("name") for room in rooms} == live_rooms


async def test_statements_show_each_reader_only_what_they_may_read(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    await world.add(
        _allow("carol", Action.MANAGE_MEMBERS, FAMILY),
        Statement(Identity("carol"), Action.DIRECT, INSTANCE, Effect.DENY, authored()),
    )
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)

    async def read(person: str, where: ResourceAddress) -> set[tuple[str, str, str]]:
        body = await get(_statements(rid[where]), person)
        assert body["outcome"] == "ok", (person, where)
        return {(_subject(s), s["action"], s["effect"]) for s in body["payload"]["items"]}

    grants = await read("unitadmin", FAMILY)
    assert ("alice", "direct", "allow") in grants and ("carol", "speak", "deny") in grants
    assert not any(action in ("manage_members", "manage_grants", "delegate")
                   for _, action, _ in grants)
    delegated = await read("unitdelegate", FAMILY)
    assert ("carol", "manage_members", "allow") in delegated
    assert ("carol", "speak", "deny") in delegated
    assert not any(action == "direct" for _, action, _ in delegated)
    assert ("carol", "direct", "deny") in await read("wsadmin", INSTANCE)
    instance = await get(_statements(rid[INSTANCE]), "unitadmin")
    assert instance["outcome"] == "nothing_found"


async def test_direct_readers_find_nothing_where_they_hold_only_manage_members(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    await world.person("split", "Split")
    await world.add(_allow("split", Action.MANAGE_GRANTS, FAMILY),
                    _allow("split", Action.MANAGE_MEMBERS, WORK))
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    held = await _raw(client, _statements(rid[WORK]), "split")
    assert json.loads(held[1])["outcome"] == "nothing_found"
    assert held == await _raw(client, _statements(UNKNOWN), "split")


async def test_who_holds_only_manage_members_finds_no_statements(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    reached = await _getter(client)("/v1/management/resources", "members")
    assert rid[FAMILY] in {item["id"] for item in reached["payload"]["items"]}
    held = await _raw(client, _statements(rid[FAMILY]), "members")
    unknown = await _raw(client, _statements(UNKNOWN), "members")
    assert json.loads(held[1])["outcome"] == "nothing_found"
    assert held == unknown


async def _silent(client_for: Callable[[Any], Any], person: str, base: World, other: World) -> None:
    get = _getter(await client_for(base.door()))
    ids = [item["id"] for item in (await get("/v1/management/resources", person))[
        "payload"]["items"]]
    first = await _every_answer(await client_for(base.door()), person, ids)
    second = await _every_answer(await client_for(other.door()), person, ids)
    assert first == second


async def test_nothing_outside_the_reach_changes_a_byte_of_any_answer(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    async def merged(world: World) -> None:
        await world.person("bob-before", "Bob")
        await world.add(_allow("bob-before", Action.VIEW, HALL))
        assert (await world.bindings.consolidate(survivor="bob", former="bob-before")).status \
            is OutcomeStatus.COMPLETE

    async def failing(world: World) -> None:
        world.directory.failing.add(GUILD_B)

    async def open_elsewhere(world: World) -> None:
        await world.open_operation("grant_access", SOUTH, subject="bob", effect="allow")

    cases: list[tuple[str, dict[str, Any], dict[str, Any], Any]] = [
        ("unitadmin", {}, {"other_unit": True}, None),
        ("roomadmin", {}, {}, lambda w: w.add(_allow("bob", Action.SPEAK, FAMILY))),
        ("unitadmin", {}, {}, lambda w: w.add(
            Statement(ANYONE, Action.VIEW, INSTANCE, Effect.ALLOW))),
        ("roomadmin", {}, {"sibling": False}, None),
        ("roomadmin", {}, {}, lambda w: w.add(_allow("bob", Action.SPEAK, SOUTH))),
        ("roomadmin", {}, {}, merged),
        ("unitdelegate", {}, {}, lambda w: w.add(_allow("bob", Action.DIRECT, FAMILY))),
        ("unitadmin", {}, {}, lambda w: w.add(_allow("carol", Action.DELEGATE, FAMILY))),
        ("spaceadmin", {"second_space": True}, {"second_space": True}, failing),
        ("roomadmin", {}, {}, open_elsewhere),
        ("spaceadmin", {}, {"twin": True}, None),
    ]
    for person, base_variant, variant, change in cases:
        base = await _seeded(tmp_path, **base_variant)
        other = await _seeded(tmp_path, **variant)
        if change is not None:
            await change(other)
        await _silent(aiohttp_client, person, base, other)


async def test_who_manages_nothing_and_an_unknown_id_find_the_same_nothing(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    pairs = [
        ("viewer", "/v1/management/resources", "roomadmin", f"/v1/management/resources/{UNKNOWN}"),
        ("viewer", f"/v1/management/resources/{rid[NORTH]}",
         "roomadmin", f"/v1/management/resources/{UNKNOWN}"),
        ("viewer", _statements(rid[NORTH]), "roomadmin", _statements(UNKNOWN)),
        ("roomadmin", _statements(rid[NORTH]), "roomadmin", _statements(UNKNOWN)),
    ]
    for who, path, other, unknown_path in pairs:
        one, two = await _raw(client, path, who), await _raw(client, unknown_path, other)
        assert json.loads(one[1])["outcome"] == "nothing_found"
        assert one == two


async def test_an_action_lost_before_release_releases_nothing(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    for path in ("/v1/management/resources", f"/v1/management/resources/{rid[HALL]}",
                 _statements(rid[HALL])):
        world.grants.lose = _allow("roomadmin", Action.MANAGE_GRANTS, HALL)
        response = await client.get(path, headers=_h("roomadmin"))
        body = await response.json()
        assert response.status == 503 and body["outcome"] == "unavailable"
        assert body["payload"] is None
        assert (await world.authority.publish()).status is OutcomeStatus.COMPLETE


async def test_an_unpublished_narrowing_is_not_in_force_and_one_for_anyone_is_unavailable(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    out = await world.statements.change(
        release=(_allow("bob", Action.VIEW, HALL),), narrow=(Identity("bob"),),
        operation_id="op-narrow-bob")
    assert out.status is OutcomeStatus.COMPLETE
    items = (await get(_statements(rid[HALL]), "roomadmin"))["payload"]["items"]
    assert [(_subject(s), s["in_force"]) for s in items] == [("anyone", True), ("bob", False)]
    await world.statements.change(
        release=(Statement(ANYONE, Action.SPEAK, HALL, Effect.ALLOW, authored()),),
        narrow=(ANYONE,), operation_id="op-narrow-anyone")
    for path in ("/v1/management/resources", _statements(rid[HALL])):
        response = await client.get(path, headers=_h("roomadmin"))
        assert response.status == 503
        assert (await response.json())["outcome"] == "unavailable"


async def test_an_open_operation_counts_only_on_its_own_resource(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)

    async def hall() -> dict[str, Any]:
        return await get(_statements(rid[HALL]), "roomadmin")

    await world.open_operation("grant_access", HALL, subject="bob", effect="allow")
    assert [(_subject(s), s["in_force"]) for s in (await hall())["payload"]["items"]] == [
        ("anyone", True), ("bob", False)]
    north = (await get(_statements(rid[NORTH]), "unitadmin"))["payload"]["items"]
    assert [(_subject(s), s["in_force"]) for s in north] == [("bob", True)]


async def test_an_open_change_of_anyone_or_of_no_known_subject(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    granted = await _seeded(tmp_path)
    await granted.open_operation("grant_access", HALL, subject=None, effect="allow")
    get = _getter(await aiohttp_client(granted.door()))
    rid = await ids_of(get)
    items = (await get(_statements(rid[HALL]), "roomadmin"))["payload"]["items"]
    assert [(_subject(s), s["in_force"]) for s in items] == [("anyone", False), ("bob", True)]

    for kind, snapshot in (
        ("revoke_access", {"subject": None, "effect": "allow"}),
        ("grant_access", {"effect": "allow"}),
    ):
        world = await _seeded(tmp_path)
        await world.open_operation(kind, HALL, **snapshot)
        client = await aiohttp_client(world.door())
        response = await client.get(_statements(rid[HALL]), headers=_h("roomadmin"))
        assert response.status == 503, kind
        assert (await response.json())["outcome"] == "unavailable"


async def test_a_retired_room_under_a_live_parent_is_listed_retired_and_without_effect(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    await world.add(_allow("bob", Action.VIEW, SIDE))
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    world.directory.channels[GUILD] = {CHANNEL: "hall"}
    side = await get(f"/v1/management/resources/{rid[SIDE]}", "spaceadmin")
    assert side["outcome"] == "ok"
    assert side["payload"]["retired"] is True and side["payload"]["parent"] == rid[SPACE]
    assert side["payload"]["actions"] == ["delegate", "manage_grants"]
    held = await get(_statements(rid[SIDE]), "spaceadmin")
    assert [(_subject(s), s["in_force"]) for s in held["payload"]["items"]] == [("bob", False)]
    roomadmin = await get(f"/v1/management/resources/{rid[SIDE]}", "roomadmin")
    assert roomadmin["outcome"] == "nothing_found"


async def test_a_failed_listing_of_one_space_is_partial_and_leaves_the_rest_intact(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path, second_space=True)
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    whole = await get("/v1/management/resources", "wsadmin")
    world.directory.failing.add(GUILD_B)
    partial = await get("/v1/management/resources", "wsadmin")
    assert partial["outcome"] == "ok"
    assert partial["from"] == {"source": "people.resources", "complete": False,
                               "failed": ["people.discovery"]}
    assert (whole["payload"]["complete"], partial["payload"]["complete"]) == (True, False)
    before = {item["id"]: item for item in whole["payload"]["items"]}
    after = {item["id"]: item for item in partial["payload"]["items"]}
    assert after.pop(rid[SPACE_B])["listing"] == "unavailable"
    assert before.pop(rid[SPACE_B])["listing"] == "complete"
    assert after == before
    failed = await get(f"/v1/management/resources/{rid[SPACE_B]}", "wsadmin")
    assert failed["from"]["complete"] is False
    beside = await get(f"/v1/management/resources/{rid[HALL]}", "wsadmin")
    assert beside["from"]["complete"] is True


async def test_a_listing_that_fails_while_the_reach_is_asked_still_makes_the_answer_partial(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    world.directory.fail_from = world.directory.calls + 2
    body = await get("/v1/management/resources", "wsadmin")
    assert body["outcome"] == "ok" and body["from"]["complete"] is False
    space = next(item for item in body["payload"]["items"] if item["id"] == rid[SPACE])
    assert space["listing"] == "unavailable"


async def test_a_room_known_from_a_failed_listing_is_partial_only_to_who_manages_its_space(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    world.directory.failing.add(GUILD)
    for person, complete in (("wsadmin", False), ("roomadmin", True)):
        room = await get(f"/v1/management/resources/{rid[HALL]}", person)
        assert room["outcome"] == "ok" and room["from"]["complete"] is complete, person


async def test_several_sources_are_one_item_since_its_earliest_and_a_list_named_in_reach(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path, twin=True)
    first, later = datetime(2026, 12, 2, tzinfo=UTC), datetime(2026, 12, 3, tzinfo=UTC)
    world.reads.since[_allow("bob", Action.VIEW, HALL)] = later
    world.reads.since[Statement(
        Identity("bob"), Action.VIEW, HALL, Effect.ALLOW, derived_from(ROSTER))] = first
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)

    async def bob_on_hall(person: str) -> list[dict[str, Any]]:
        body = await get(_statements(rid[HALL]), person)
        return [s for s in body["payload"]["items"] if _subject(s) == "bob"]

    inside = await bob_on_hall("spaceadmin")
    assert len(inside) == 1
    assert inside[0]["subject"] == {"id": "bob", "name": "Bob"}
    assert datetime.fromisoformat(inside[0]["since"]) == first
    assert inside[0]["sources"] == [
        {"kind": "authored"}, {"kind": "member_list", "resource": rid[SPACE]}]
    assert (await bob_on_hall("wsadmin"))[0]["sources"] == inside[0]["sources"]
    outside = await bob_on_hall("roomadmin")
    assert outside[0]["sources"] == [{"kind": "authored"}, {"kind": "member_list"}]

    for services in ({}, {SYNC_SERVICE: frozenset({"discord", "whatsapp"})}):
        unnamed = await _seeded(tmp_path, services=services)
        get = _getter(await aiohttp_client(unnamed.door()))
        body = await get(_statements(rid[HALL]), "spaceadmin")
        bob = [s for s in body["payload"]["items"] if _subject(s) == "bob"]
        assert bob[0]["sources"] == [{"kind": "authored"}, {"kind": "member_list"}], services


async def test_a_suspended_and_an_unregistered_subject_are_shown_plainly(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    await world.person("dora", "Dora")
    await world.add(_allow("dora", Action.VIEW, HALL), _allow("ghost", Action.VIEW, HALL))
    await world.bindings.set_lifecycle(person_id="dora", lifecycle=PersonLifecycle.SUSPENDED)
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    items = (await get(_statements(rid[HALL]), "roomadmin"))["payload"]["items"]
    subjects = [s["subject"] for s in items if s["subject"] != "anyone"]
    assert subjects == [{"id": "bob", "name": "Bob"}, {"id": "dora", "name": "Dora"},
                        {"id": "ghost", "name": None}]


async def test_answers_page_and_a_cursor_minted_for_another_resource_is_refused(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    for first_path, whole_path in (
        ("/v1/management/resources?limit=2", "/v1/management/resources"),
        (_statements(rid[HALL]) + "&limit=1", _statements(rid[HALL])),
    ):
        whole = (await get(whole_path, "spaceadmin"))["payload"]["items"]
        assert len(whole) >= 3
        walked: list[Any] = []
        path = first_path
        while True:
            page = (await get(path, "spaceadmin"))["payload"]
            walked += page["items"]
            assert page["complete"] is True
            if page["next_cursor"] is None:
                break
            path = f"{first_path}&cursor={page['next_cursor']}"
        assert walked == whole
    page = (await get(_statements(rid[HALL]) + "&limit=1", "spaceadmin"))["payload"]
    elsewhere = f"{_statements(rid[SPACE])}&limit=1&cursor={page['next_cursor']}"
    response = await client.get(elsewhere, headers=_h("spaceadmin"))
    assert response.status == 400


async def test_no_answer_log_span_or_metric_carries_a_platform_id_or_raw_source(
    aiohttp_client: Any, tmp_path: Path, caplog: Any, monkeypatch: Any,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    world = await _seeded(tmp_path)
    world.directory.failing.add(GUILD)
    client = await aiohttp_client(world.door())
    caplog.set_level(logging.DEBUG)
    seen = b""
    for person in ADMINS:
        ids = [i["id"] for i in (await _getter(client)(
            "/v1/management/resources", person))["payload"]["items"]]
        seen += b"".join(body for _, body in (await _every_answer(client, person, ids)).values())
    world.reads.down = True
    ids = [i["id"] for i in (await _getter(client)(
        "/v1/management/resources", "wsadmin"))["payload"]["items"]]
    seen += b"".join(body for _, body in (await _every_answer(client, "wsadmin", ids)).values())
    assert b'"outcome":"unavailable"' in seen.replace(b" ", b"")
    spans = exporter.get_finished_spans()
    assert spans
    rendered = (
        seen.decode() + caplog.text + world.metrics.render()
        + "".join(span.to_json() for span in spans)
    )
    for secret in (GUILD, CHANNEL, SIBLING, "sig-north", "sig-south", "sig-desk", PHONE,
                   SYNC_SERVICE, "sync:", "signal/", "discord/", *world.operations):
        assert secret not in rendered


async def test_the_grant_store_is_asked_twice_whatever_the_number_of_resources(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    counts = []
    for channels in (2, 40):
        world = await _seeded(tmp_path)
        world.directory.channels[GUILD] = {f"3{n:017d}": f"room-{n}" for n in range(channels)}
        get = _getter(await aiohttp_client(world.door()))
        rid = await ids_of(get)
        for path in ("/v1/management/resources", _statements(rid[FAMILY])):
            world.grants.asks = 0
            body = await get(path, "wsadmin")
            assert body["outcome"] == "ok"
            counts.append(world.grants.asks)
    assert counts == [2, 2, 2, 2]
