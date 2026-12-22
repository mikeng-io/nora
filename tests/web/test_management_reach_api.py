"""Web tests for `management` `resources` and `statements`: an administrator sees the part of the
tree they manage and the statements standing there, and nothing tells them there is a rest."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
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
from nora.domain.identity import Identifier, room_handle
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.observations import object_handle
from nora.domain.resource_registry import (
    room_address,
    space_address,
    unit_address,
    workspace_address,
)
from nora.domain.rollup import room_key
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_reads import FakeStatementReads
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
GUILD = "100000000000000777"
GUILD_B = "100000000000000888"
CHANNEL, SIBLING = "300000000000000001", "300000000000000002"
CHANNEL_B = "300000000000000009"
PHONE = "+15550107001"
ROSTER = "sync:" + json.dumps(["roster-bridge", GUILD], separators=(",", ":"))

HOME, FAMILY, WORK = workspace_address("home"), unit_address("family"), unit_address("work")
NORTH, SOUTH = room_address("signal", "sig-north"), room_address("signal", "sig-south")
DESK = room_address("signal", "sig-desk")
SPACE, SPACE_B = space_address("discord", GUILD), space_address("discord", GUILD_B)
HALL = room_address("discord", f"{GUILD}/{CHANNEL}")
SIDE = room_address("discord", f"{GUILD}/{SIBLING}")

ADMINS = {
    "wsadmin": (HOME, (Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE)),
    "unitadmin": (FAMILY, (Action.MANAGE_GRANTS,)),
    "unitdelegate": (FAMILY, (Action.DELEGATE,)),
    "spaceadmin": (SPACE, (Action.MANAGE_GRANTS, Action.DELEGATE)),
    "roomadmin": (HALL, (Action.MANAGE_GRANTS,)),
}
_VOLATILE = re.compile(rb'"(when|trace)":\s*(?:"[^"]*"|null)')


def rid(address: ResourceAddress) -> str:
    if address.kind.value == "group_room":
        platform, _, cid = address.key.partition("/")
        return room_handle(room_key(platform, cid))
    return object_handle({"workspace": "workspace", "unit": "unit", "space": "space"}[
        address.kind.value], address.key)


def policy_text(*, other_unit: bool, second_space: bool) -> str:
    text = (
        'default = "deny"\n\n[dm]\npersons = ["alice"]\n\n'
        '[units.family]\nworkspace = "home"\nprimary = true\n\n'
        '[units.work]\nworkspace = "home"\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-north"\nlabel = "North"\n'
        'unit = "family"\npersons = ["alice"]\ndescription = "the kitchen table"\n'
        'home_room = true\nproactive = true\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-south"\nlabel = "South"\n'
        'unit = "family"\npersons = ["alice"]\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-desk"\nlabel = "Desk"\n'
        'unit = "work"\npersons = ["alice"]\n\n'
        f'[[conversations]]\nplatform = "discord"\nguild = "{GUILD}"\n'
        'label = "Family Guild"\nunit = "family"\npersons = ["alice"]\n'
    )
    if second_space:
        text += (
            f'\n[[conversations]]\nplatform = "discord"\nguild = "{GUILD_B}"\n'
            'label = "Work Guild"\nunit = "work"\npersons = ["alice"]\n'
        )
    if other_unit:
        text += (
            '\n[units.other]\nworkspace = "away"\n\n'
            '[[conversations]]\nplatform = "signal"\nid = "sig-away"\nlabel = "Away"\n'
            'unit = "other"\npersons = ["alice"]\n'
        )
    return text


class _Directory(StaticChannelDirectory):
    """A channel directory whose listing of one guild can fail, and whose channels can change."""

    def __init__(self, channels: dict[str, dict[str, str]]) -> None:
        super().__init__(channels)
        self.channels = channels
        self.failing: set[str] = set()

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        if guild_id in self.failing:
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
    bindings: FakeBindingStore = field(default_factory=FakeBindingStore)
    sessions: FakeSessionAuthority = field(default_factory=FakeSessionAuthority)
    statements: FakeStatementRecord = field(default_factory=FakeStatementRecord)
    grants: _CountingGrants = field(default_factory=_CountingGrants)
    operations: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        guild = {CHANNEL: "hall", **({SIBLING: "side"} if self.sibling else {})}
        second = {GUILD_B: {CHANNEL_B: "desk-two"}} if self.second_space else {}
        channels = {GUILD: guild, **second}
        self.directory = _Directory(channels)
        path = self.tmp / f"policy-{uuid4().hex[:6]}.toml"
        path.write_text(policy_text(other_unit=self.other_unit, second_space=self.second_space))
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

    async def add(self, *added: Statement, publish: bool = True) -> None:
        self.operations.append(f"op-{uuid4().hex}")
        out = await self.statements.change(add=added, operation_id=self.operations[-1])
        assert out.status is OutcomeStatus.COMPLETE
        if publish:
            assert (await self.authority.publish()).status is OutcomeStatus.COMPLETE

    def door(self) -> Any:
        routes = public_routes(
            bindings=self.bindings, sessions=self.sessions, topology=self.topology,
            authority=self.authority, statement_reads=self.reads, statements=self.statements,
        )
        return build_public_door(
            routes=routes, metrics=Metrics(), bindings=self.bindings, sessions=self.sessions)


def _allow(person: str, action: Action, resource: ResourceAddress) -> Statement:
    return Statement(Identity(person), action, resource, Effect.ALLOW, authored())


async def _seeded(
    tmp: Path, *, other_unit: bool = False, second_space: bool = False, sibling: bool = True,
) -> World:
    world = World(tmp, other_unit=other_unit, second_space=second_space, sibling=sibling)
    for person in (*ADMINS, "viewer", "bob", "carol"):
        await world.person(person, person.title())
    await world.person("alice", "Alice", Identifier("signal", "phone", PHONE))
    await world.add(
        *(_allow(p, a, where) for p, (where, actions) in ADMINS.items() for a in actions),
        _allow("viewer", Action.SPEAK, HOME), _allow("viewer", Action.VIEW, HOME),
        _allow("alice", Action.DIRECT, FAMILY), _allow("bob", Action.VIEW, NORTH),
        _allow("bob", Action.VIEW, HALL),
        Statement(Identity("bob"), Action.VIEW, HALL, Effect.ALLOW, derived_from(ROSTER)),
        Statement(ANYONE, Action.SPEAK, HALL, Effect.ALLOW, authored()),
        Statement(Identity("carol"), Action.SPEAK, FAMILY, Effect.DENY, authored()),
    )
    return world


def _h(person: str) -> dict[str, str]:
    return {"Authorization": f"Bearer token-{person}"}


async def _json(client: Any, path: str, person: str) -> dict[str, Any]:
    response = await client.get(path, headers=_h(person))
    body: dict[str, Any] = await response.json()
    return body


async def _every_answer(client: Any, person: str, ids: list[str]) -> dict[str, bytes]:
    """Every answer the caller can ask for about `ids`, with `when` and `trace` masked."""
    paths = ["/v1/management/resources"]
    for rid in ids:
        paths += [f"/v1/management/resources/{rid}", f"/v1/management/statements?resource={rid}"]
    answers = {}
    for path in paths:
        response = await client.get(path, headers=_h(person))
        answers[path] = _VOLATILE.sub(b"", await response.read())
    return answers


async def test_each_administrator_sees_exactly_their_part_and_their_actions(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    expected = {
        "wsadmin": {HOME, FAMILY, WORK, NORTH, SOUTH, DESK, SPACE, HALL, SIDE},
        "unitadmin": {FAMILY, NORTH, SOUTH, SPACE, HALL, SIDE},
        "spaceadmin": {SPACE, HALL, SIDE},
        "roomadmin": {HALL},
    }
    for person, part in expected.items():
        body = await _json(client, "/v1/management/resources", person)
        assert body["outcome"] == "ok" and body["from"]["complete"] is True
        items = {item["id"]: item for item in body["payload"]["items"]}
        assert set(items) == {rid(a) for a in part}
        held = sorted(a.value for a in ADMINS[person][1])
        assert all(item["actions"] == held for item in items.values())
        top = rid(ADMINS[person][0])
        assert items[top]["parent"] is None
        assert all(item["parent"] in items for rid, item in items.items() if rid != top)
    hall = (await _json(client, f"/v1/management/resources/{rid(HALL)}", "roomadmin"))["payload"]
    assert hall == {
        "id": rid(HALL), "kind": "room", "name": "hall", "parent": None,
        "actions": ["manage_grants"], "platform": "discord", "origin": "discovered",
        "retired": False, "settings": {
            "ambient": False, "tools": [], "location_disclosure": False, "home_room": False,
            "proactive": False, "voice": False},
    }
    north = (await _json(client, f"/v1/management/resources/{rid(NORTH)}", "unitadmin"))
    assert north["payload"]["settings"]["purpose"] == "the kitchen table"
    assert north["payload"]["settings"]["home_room"] is True
    assert north["payload"]["parent"] == rid(FAMILY)
    space = (await _json(client, f"/v1/management/resources/{rid(SPACE)}", "spaceadmin"))
    assert space["payload"]["listing"] == "complete" and "settings" not in space["payload"]


async def test_statements_show_each_reader_only_what_they_may_read(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    await world.add(_allow("carol", Action.MANAGE_MEMBERS, FAMILY))
    client = await aiohttp_client(world.door())

    async def family(person: str) -> set[tuple[str, str, str]]:
        body = await _json(client, f"/v1/management/statements?resource={rid(FAMILY)}", person)
        assert body["outcome"] == "ok"
        return {
            (s["subject"] if s["subject"] == "anyone" else s["subject"]["id"], s["action"],
             s["effect"]) for s in body["payload"]["items"]
        }

    grants = await family("unitadmin")
    assert ("alice", "direct", "allow") in grants and ("carol", "speak", "deny") in grants
    assert not any(action in ("manage_members", "manage_grants", "delegate")
                   for _, action, _ in grants)
    delegated = await family("unitdelegate")
    assert ("carol", "manage_members", "allow") in delegated
    assert ("carol", "speak", "deny") in delegated
    assert not any(action == "direct" for _, action, _ in delegated)


async def _silent(client_for: Callable[[Any], Any], person: str, base: World, other: World) -> None:
    ids = [item["id"] for item in (await _json(
        await client_for(base.door()), "/v1/management/resources", person))["payload"]["items"]]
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

    cases: list[tuple[str, dict[str, bool], Any]] = [
        ("wsadmin", {"other_unit": True}, None),
        ("roomadmin", {}, lambda w: w.add(_allow("bob", Action.SPEAK, FAMILY))),
        ("unitadmin", {}, lambda w: w.add(Statement(ANYONE, Action.VIEW, HOME, Effect.ALLOW))),
        ("roomadmin", {"sibling": False}, None),
        ("roomadmin", {}, lambda w: w.add(_allow("bob", Action.SPEAK, SOUTH))),
        ("roomadmin", {}, merged),
        ("unitdelegate", {}, lambda w: w.add(_allow("bob", Action.DIRECT, FAMILY))),
        ("unitadmin", {}, lambda w: w.add(_allow("carol", Action.DELEGATE, FAMILY))),
    ]
    for person, variant, change in cases:
        base = await _seeded(tmp_path)
        other = await _seeded(tmp_path, **variant)
        if change is not None:
            await change(other)
        await _silent(aiohttp_client, person, base, other)


async def test_who_manages_nothing_and_an_unknown_id_find_the_same_nothing(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    unknown = object_handle("unit", "never-declared")
    pairs = [
        ("viewer", "/v1/management/resources", "roomadmin", f"/v1/management/resources/{unknown}"),
        ("viewer", f"/v1/management/resources/{rid(NORTH)}",
         "roomadmin", f"/v1/management/resources/{unknown}"),
        ("viewer", f"/v1/management/statements?resource={rid(NORTH)}",
         "roomadmin", f"/v1/management/statements?resource={unknown}"),
        ("roomadmin", f"/v1/management/statements?resource={rid(NORTH)}",
         "roomadmin", f"/v1/management/statements?resource={unknown}"),
    ]
    for who, path, other, unknown_path in pairs:
        one = await client.get(path, headers=_h(who))
        two = await client.get(unknown_path, headers=_h(other))
        raw_one, raw_two = await one.read(), await two.read()
        assert json.loads(raw_one)["outcome"] == "nothing_found"
        assert one.status == two.status == 200
        assert _VOLATILE.sub(b"", raw_one) == _VOLATILE.sub(b"", raw_two)


async def test_an_action_lost_before_release_releases_nothing(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    for path in ("/v1/management/resources",
                 f"/v1/management/resources/{rid(HALL)}",
                 f"/v1/management/statements?resource={rid(HALL)}"):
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
    out = await world.statements.change(
        release=(_allow("bob", Action.VIEW, HALL),), narrow=(Identity("bob"),),
        operation_id="op-narrow-bob")
    assert out.status is OutcomeStatus.COMPLETE
    body = await _json(client, f"/v1/management/statements?resource={rid(HALL)}", "roomadmin")
    items = body["payload"]["items"]
    bob = [s for s in items if s["subject"] != "anyone"]
    assert [s["in_force"] for s in bob] == [False]
    assert [s["in_force"] for s in items if s["subject"] == "anyone"] == [True]
    await world.statements.change(narrow=(ANYONE,), operation_id="op-narrow-anyone")
    for path in ("/v1/management/resources", f"/v1/management/statements?resource={rid(HALL)}"):
        response = await client.get(path, headers=_h("roomadmin"))
        assert response.status == 503
        assert (await response.json())["outcome"] == "unavailable"


async def test_a_retired_room_under_a_live_parent_is_listed_retired_and_without_effect(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    await world.add(_allow("bob", Action.VIEW, SIDE))
    client = await aiohttp_client(world.door())
    world.directory.channels[GUILD] = {CHANNEL: "hall"}
    side = await _json(client, f"/v1/management/resources/{rid(SIDE)}", "spaceadmin")
    assert side["outcome"] == "ok"
    assert side["payload"]["retired"] is True and side["payload"]["parent"] == rid(SPACE)
    assert side["payload"]["actions"] == ["delegate", "manage_grants"]
    held = await _json(client, f"/v1/management/statements?resource={rid(SIDE)}", "spaceadmin")
    assert [(s["subject"]["id"], s["in_force"]) for s in held["payload"]["items"]] == [
        ("bob", False)]
    roomadmin = await _json(client, f"/v1/management/resources/{rid(SIDE)}", "roomadmin")
    assert roomadmin["outcome"] == "nothing_found"


async def test_a_failed_listing_of_one_space_is_partial_and_leaves_the_rest_intact(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path, second_space=True)
    client = await aiohttp_client(world.door())
    whole = await _json(client, "/v1/management/resources", "wsadmin")
    world.directory.failing.add(GUILD_B)
    partial = await _json(client, "/v1/management/resources", "wsadmin")
    assert partial["outcome"] == "ok"
    assert partial["from"] == {"source": "people.resources", "complete": False,
                               "failed": ["people.discovery"]}
    before = {item["id"]: item for item in whole["payload"]["items"]}
    after = {item["id"]: item for item in partial["payload"]["items"]}
    assert after.pop(rid(SPACE_B))["listing"] == "unavailable"
    assert before.pop(rid(SPACE_B))["listing"] == "complete"
    assert after == before
    space_only = await _json(client, "/v1/management/resources", "spaceadmin")
    assert space_only["from"]["complete"] is True


async def test_several_sources_are_one_item_and_a_list_outside_reach_is_not_named(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())

    async def bob_on_hall(person: str) -> list[dict[str, Any]]:
        body = await _json(client, f"/v1/management/statements?resource={rid(HALL)}", person)
        return [s for s in body["payload"]["items"]
                if s["subject"] != "anyone" and s["subject"]["id"] == "bob"]

    inside = await bob_on_hall("spaceadmin")
    assert len(inside) == 1
    assert inside[0]["subject"] == {"id": "bob", "name": "Bob"}
    assert inside[0]["sources"] == [
        {"kind": "authored"}, {"kind": "member_list", "resource": rid(SPACE)}]
    outside = await bob_on_hall("roomadmin")
    assert outside[0]["sources"] == [{"kind": "authored"}, {"kind": "member_list"}]


async def test_no_answer_log_span_or_metric_carries_a_platform_id_or_raw_source(
    aiohttp_client: Any, tmp_path: Path, caplog: Any, monkeypatch: Any,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    world = await _seeded(tmp_path)
    world.directory.failing.add(GUILD)
    metrics = Metrics()
    door = build_public_door(
        routes=public_routes(
            bindings=world.bindings, sessions=world.sessions, topology=world.topology,
            authority=world.authority, statement_reads=world.reads, statements=world.statements),
        metrics=metrics, bindings=world.bindings, sessions=world.sessions)
    client = await aiohttp_client(door)
    caplog.set_level(logging.DEBUG)
    seen = b""
    for person in ADMINS:
        ids = [i["id"] for i in (await _json(
            client, "/v1/management/resources", person))["payload"]["items"]]
        seen += b"".join((await _every_answer(client, person, ids)).values())
    world.reads.down = True
    seen += b"".join((await _every_answer(client, "wsadmin", [rid(HALL)])).values())
    assert b'"outcome":"unavailable"' in seen.replace(b" ", b"")
    spans = exporter.get_finished_spans()
    assert spans
    rendered = (
        seen.decode() + caplog.text + metrics.render()
        + "".join(span.to_json() for span in spans)
    )
    for secret in (GUILD, CHANNEL, SIBLING, "sig-north", "sig-south", "sig-desk", PHONE,
                   "roster-bridge", "sync:", "signal/", "discord/", *world.operations):
        assert secret not in rendered


async def test_the_grant_store_is_asked_twice_whatever_the_number_of_resources(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    counts = []
    for channels in (2, 40):
        world = await _seeded(tmp_path)
        world.directory.channels[GUILD] = {f"3{n:017d}": f"room-{n}" for n in range(channels)}
        client = await aiohttp_client(world.door())
        for path in ("/v1/management/resources",
                     f"/v1/management/statements?resource={rid(FAMILY)}"):
            world.grants.asks = 0
            body = await _json(client, path, "wsadmin")
            assert body["outcome"] == "ok"
            counts.append(world.grants.asks)
    assert counts == [2, 2, 2, 2]
