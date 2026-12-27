"""Integration test: the public door over real Postgres and the pinned Keto serves `management`
`resources`, `statements`, `subjects`, `people` and `changes`, each administrator seeing exactly
their part."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
from sqlalchemy import event

from nora.app.api import build_public_door, public_routes
from nora.domain.access_contract import (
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
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import INSTANCE
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, KetoGrantStore, SqlStatementReads
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.session_authority import FakeSessionAuthority
from tests.integration.managed_ory import keto_module as keto_module
from tests.web.test_management_reach_api import (
    ADMINS,
    CHANNEL,
    DESK,
    FAMILY,
    GUILD,
    HALL,
    NORTH,
    ROSTER,
    SERVICES,
    SIBLING,
    SIDE,
    SOUTH,
    SPACE,
    WORK,
    ids_of,
    policy_text,
)
from tests.web.test_management_subjects_api import (
    _cursor_after,
    _flat,
    _subjects,
    _union_of_statements,
    _walk,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
PART = {
    "wsadmin": {INSTANCE, FAMILY, WORK, NORTH, SOUTH, DESK, SPACE, HALL, SIDE},
    "unitadmin": {FAMILY, NORTH, SOUTH, SPACE, HALL, SIDE},
    "spaceadmin": {SPACE, HALL, SIDE},
    "roomadmin": {HALL},
}


async def _register(bindings: SqlBindingStore, person: str, name: str) -> None:
    out = await bindings.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=name),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", str(uuid4()))}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE


def _allow(person: str, action: Action, resource: ResourceAddress, source: Any = None) -> Statement:
    return Statement(Identity(person), action, resource, Effect.ALLOW, source or authored())


async def test_each_administrator_reads_their_part_over_postgres_and_keto(
    tmp_path: Path, clean_pg_url: str, keto_module: tuple[str, str],
) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(policy_text(other_unit=True, second_space=False))
    policy = load_policy(path, channels=StaticChannelDirectory(
        {GUILD: {CHANNEL: "hall", SIBLING: "side"}}))
    topology = FileTopologySource(policy)
    sessions = FakeSessionAuthority()
    engine = create_sql_engine(clean_pg_url)
    try:
        bindings, statements = SqlBindingStore(engine), SqlStatementRecord(engine)
        for person in (*PART, "bob", "bob-before"):
            await _register(bindings, person, person.title())
            sessions.mint(f"token-{person}", PersonSession(
                session_id=f"sess-{person}", external_id=person, authenticated_at=NOW,
                expires_at=NOW + timedelta(days=1), methods=("code",)))
        out = await statements.change(add=(
            *(_allow(p, a, ADMINS[p][0]) for p in PART for a in ADMINS[p][1]),
            _allow("bob", Action.VIEW, HALL), _allow("bob-before", Action.VIEW, HALL),
            _allow("bob", Action.VIEW, HALL, derived_from(ROSTER)),
            _allow("bob", Action.SPEAK, SOUTH),
        ), operation_id="op-seed-reach")
        assert out.status is OutcomeStatus.COMPLETE
        merged = await bindings.consolidate(survivor="bob", former="bob-before")
        assert merged.status is OutcomeStatus.COMPLETE
        read_url, write_url = keto_module
        async with aiohttp.ClientSession() as http:
            keto = KetoClient(http, read_url=read_url, write_url=write_url)
            authority = AuthorityService(bindings, statements, KetoGrantStore(keto), topology)
            assert (await authority.publish()).status is OutcomeStatus.COMPLETE
            door = build_public_door(
                routes=public_routes(
                    bindings=bindings, sessions=sessions, topology=topology, authority=authority,
                    statement_reads=SqlStatementReads(engine), statements=statements,
                    roster_services=SERVICES),
                metrics=Metrics(), bindings=bindings, sessions=sessions)
            runner = await serve(door, 0, host="127.0.0.1")
            try:
                base = f"http://127.0.0.1:{runner.addresses[0][1]}"

                async def get(route: str, person: str) -> dict[str, Any]:
                    headers = {"Authorization": f"Bearer token-{person}"}
                    async with http.get(f"{base}{route}", headers=headers) as response:
                        body: dict[str, Any] = await response.json()
                        return body

                rid = await ids_of(get)
                for person, part in PART.items():
                    body = await get("/v1/management/resources", person)
                    assert body["outcome"] == "ok", person
                    items = body["payload"]["items"]
                    # The older file has the unit `other` in a workspace of its own. It is under
                    # the one instance like every unit, so whoever manages that reaches it too.
                    away = {item.get("name") for item in items if item["id"] not in rid.values()}
                    assert away == ({"Other", "Away"} if person == "wsadmin" else set()), person
                    assert {item["id"] for item in items if item.get("name") not in away} == {
                        rid[a] for a in part}, person
                    held = sorted(action.value for action in ADMINS[person][1])
                    assert {tuple(item["actions"]) for item in items} == {tuple(held)}, person

                hall = await get(f"/v1/management/statements?resource={rid[HALL]}", "spaceadmin")
                bob = [s for s in hall["payload"]["items"]
                       if s["subject"] != "anyone" and s["subject"]["id"].startswith("bob")]
                assert [(s["subject"], s["action"], s["sources"]) for s in bob] == [(
                    {"id": "bob", "name": "Bob"}, "view",
                    [{"kind": "authored"}, {"kind": "member_list", "resource": rid[SPACE]}],
                )]
                assert bob[0]["in_force"] is True
                south = await get(f"/v1/management/statements?resource={rid[SOUTH]}", "spaceadmin")
                assert south["outcome"] == "nothing_found"
            finally:
                await runner.cleanup()
    finally:
        await engine.dispose()


@dataclass
class _Served:
    client: Any
    bindings: SqlBindingStore
    statements: SqlStatementRecord
    authority: AuthorityService
    sessions: FakeSessionAuthority
    #: Every SQL statement the engine sent, in order.
    sent: list[str]

    async def person(self, person: str, name: str) -> None:
        await _register(self.bindings, person, name)
        self.signed_in(person)

    def signed_in(self, person: str) -> None:
        self.sessions.mint(f"token-{person}", PersonSession(
            session_id=f"sess-{person}", external_id=person, authenticated_at=NOW,
            expires_at=NOW + timedelta(days=1), methods=("code",)))

    async def add(self, *added: Statement) -> None:
        out = await self.statements.change(add=added, operation_id=f"op-{uuid4().hex}")
        assert out.status is OutcomeStatus.COMPLETE
        assert (await self.authority.publish()).status is OutcomeStatus.COMPLETE


class _Client:
    """A test client over a served door: `get` answers like the web tests' getter."""

    def __init__(self, http: aiohttp.ClientSession, base: str) -> None:
        self._http, self._base = http, base

    async def get(self, route: str, headers: dict[str, str]) -> Any:
        return _Answer(await self._http.get(f"{self._base}{route}", headers=headers))


class _Answer:
    def __init__(self, response: aiohttp.ClientResponse) -> None:
        self.status, self._response = response.status, response

    async def json(self) -> Any:
        return await self._response.json()

    async def read(self) -> bytes:
        return await self._response.read()


@asynccontextmanager
async def _served(
    tmp_path: Path, pg_url: str, keto: tuple[str, str], *, rooms: int = 0,
) -> AsyncIterator[_Served]:
    """The door over `pg_url` and `keto`, its space holding `rooms` more channels."""
    path = tmp_path / f"rooms-{rooms}" / "policy.toml"
    path.parent.mkdir()
    path.write_text(policy_text(other_unit=True, second_space=False))
    more = {f"4{rooms:03d}{n:014d}": f"room-{rooms}-{n}" for n in range(rooms)}
    channels = {GUILD: {CHANNEL: "hall", SIBLING: "side", **more}}
    policy = load_policy(path, channels=StaticChannelDirectory(channels))
    topology = FileTopologySource(policy)
    sessions = FakeSessionAuthority()
    engine = create_sql_engine(pg_url)
    sent: list[str] = []
    event.listen(engine.sync_engine, "before_cursor_execute",
                 lambda _c, _cur, statement, *_: sent.append(statement))
    try:
        bindings, statements = SqlBindingStore(engine), SqlStatementRecord(engine)
        async with aiohttp.ClientSession() as http:
            authority = AuthorityService(
                bindings, statements, KetoGrantStore(KetoClient(
                    http, read_url=keto[0], write_url=keto[1])), topology)
            door = build_public_door(
                routes=public_routes(
                    bindings=bindings, sessions=sessions, topology=topology, authority=authority,
                    statement_reads=SqlStatementReads(engine), statements=statements,
                    roster_services=SERVICES),
                metrics=Metrics(), bindings=bindings, sessions=sessions)
            runner = await serve(door, 0, host="127.0.0.1")
            try:
                client = _Client(http, f"http://127.0.0.1:{runner.addresses[0][1]}")
                yield _Served(client, bindings, statements, authority, sessions, sent)
            finally:
                await runner.cleanup()
    finally:
        await engine.dispose()


async def test_each_administrator_reads_in_subjects_the_union_of_their_statements(
    tmp_path: Path, clean_pg_url: str, keto_module: tuple[str, str],
) -> None:
    async with _served(tmp_path, clean_pg_url, keto_module) as door:
        for person in (*PART, "bob", "bob-before", "carol"):
            await door.person(person, person.title())
        await door.add(
            *(_allow(p, a, ADMINS[p][0]) for p in PART for a in ADMINS[p][1]),
            _allow("bob", Action.VIEW, HALL), _allow("bob-before", Action.VIEW, NORTH),
            _allow("bob", Action.VIEW, HALL, derived_from(ROSTER)),
            _allow("carol", Action.SPEAK, SOUTH), _allow("carol", Action.VIEW, INSTANCE),
            Statement(Identity("carol"), Action.SPEAK, SIDE, Effect.DENY, authored()),
        )
        merged = await door.bindings.consolidate(survivor="bob", former="bob-before")
        assert merged.status is OutcomeStatus.COMPLETE
        get = _getter(door.client)
        for person in PART:
            body = await get("/v1/management/resources", person)
            reached = {item["id"]: item for item in body["payload"]["items"]}
            top = next(rid for rid, item in reached.items() if item["parent"] is None)
            union = await _union_of_statements(door.client, person, top, reached)
            assert union, person
            subjects = await _walk(door.client, person, _subjects(top, "&limit=1"))
            assert _flat(subjects) == union, person
            assert len({str(item["subject"]) for item in subjects}) == len(subjects)


async def test_a_subjects_page_sends_as_many_sql_statements_whatever_the_places_or_people(
    tmp_path: Path, clean_pg_url: str, keto_module: tuple[str, str],
) -> None:
    counts = []
    for size in (2, 30):
        async with _served(tmp_path, clean_pg_url, keto_module, rooms=size) as door:
            if size == 2:
                await door.person("wsadmin", "Wsadmin")
                await door.add(*(_allow("wsadmin", a, INSTANCE) for a in ADMINS["wsadmin"][1]))
            door.signed_in("wsadmin")
            for n in range(size):
                await door.person(f"p{size}-{n}", f"P {size} {n}")
            await door.add(*(_allow(f"p{size}-{n}", Action.VIEW, HALL) for n in range(size)))
            get = _getter(door.client)
            rid = await ids_of(get)
            reached = (await get("/v1/management/resources?limit=50", "wsadmin"))["payload"]
            assert sum(item["kind"] == "room" for item in reached["items"]) >= size
            door.sent.clear()
            body = await get(_subjects(rid[INSTANCE], "&limit=50"), "wsadmin")
            assert body["outcome"] == "ok" and len(body["payload"]["items"]) > size
            counts.append(len(door.sent))
    assert counts[0] == counts[1]


def _getter(client: Any) -> Callable[[str, str], Awaitable[dict[str, Any]]]:
    async def get(route: str, person: str) -> dict[str, Any]:
        response = await client.get(route, headers={"Authorization": f"Bearer token-{person}"})
        body: dict[str, Any] = await response.json()
        return body
    return get


async def test_a_cursor_naming_whom_the_question_does_not_find_is_refused_alike_over_postgres(
    tmp_path: Path, clean_pg_url: str, keto_module: tuple[str, str],
) -> None:
    async with _served(tmp_path, clean_pg_url, keto_module) as door:
        for person in ("wsadmin", "roomadmin", "ann", "bob", "carol"):
            await door.person(person, person.title())
        await door.person("quiet", "")
        held = _allow("bob", Action.VIEW, HALL)
        await door.add(
            *(_allow(p, a, ADMINS[p][0]) for p in ("wsadmin", "roomadmin") for a in ADMINS[p][1]),
            _allow("ann", Action.VIEW, HALL), held, _allow("carol", Action.SPEAK, SOUTH))
        get = _getter(door.client)
        rid = await ids_of(get)
        cursor = (await get(_subjects(rid[HALL], "&limit=1"), "roomadmin"))["payload"][
            "next_cursor"]

        async def after(holder: str) -> tuple[int, bytes]:
            path = _subjects(rid[HALL], f"&limit=1&cursor={_cursor_after(cursor, holder)}")
            answer = await door.client.get(
                path, headers={"Authorization": "Bearer token-roomadmin"})
            return answer.status, await answer.read()

        assert (await after("bob"))[0] == 200
        out = await door.statements.change(release=(held,), operation_id="op-bob-leaves")
        assert out.status is OutcomeStatus.COMPLETE
        assert (await door.authority.publish()).status is OutcomeStatus.COMPLETE
        refused = {holder: await after(holder)
                   for holder in ("carol", "nobody-known", "quiet", "bob", "ann" + chr(0))}
        assert refused["carol"][0] == 400
        assert len(set(refused.values())) == 1, refused


async def test_people_and_changes_over_postgres_say_nothing_of_what_is_out_of_reach(
    tmp_path: Path, clean_pg_url: str, keto_module: tuple[str, str],
) -> None:
    async with _served(tmp_path, clean_pg_url, keto_module) as door:
        for person in ("wsadmin", "unitadmin", "ann", "bob", "eve"):
            await door.person(person, person.title())
        for person, room in (("ann", "sig-north"), ("eve", "sig-desk")):
            await door.bindings.set_membership(
                person_id=person, scope=Scope(ScopeKind.ROOM, f"signal/{room}"), member=True,
                source="registration")
        held = _allow("bob", Action.VIEW, NORTH)
        await door.add(
            *(_allow(p, a, ADMINS[p][0]) for p in ("wsadmin", "unitadmin") for a in ADMINS[p][1]),
            held, _allow("bob", Action.VIEW, NORTH, derived_from(ROSTER)))
        assert (await door.statements.change(
            release=(held,), operation_id="op-back")).status is OutcomeStatus.COMPLETE
        get = _getter(door.client)
        rid = await ids_of(get)
        paths = (f"/v1/management/people?within={rid[FAMILY]}",
                 f"/v1/management/changes?resource={rid[NORTH]}")
        people, changes = [await get(path, "unitadmin") for path in paths]
        assert [(p["id"], [a["platform"] for a in p["accounts"]])
                for p in people["payload"]["items"]] == [("ann", ["signal"]), ("bob", [])]
        assert [(c["kind"], c["subject"]["id"], c["source"])
                for c in changes["payload"]["items"]] == [
            ("taken_back", "bob", {"kind": "authored"}),
            ("given", "bob", {"kind": "authored"}),
            ("given", "bob", {"kind": "member_list", "resource": rid[SPACE]})]

        await door.add(_allow("eve", Action.VIEW, INSTANCE), _allow("eve", Action.SPEAK, DESK),
                       _allow("eve", Action.DELEGATE, FAMILY), _allow("ann", Action.VIEW, DESK))

        again = [await get(path, "unitadmin") for path in paths]
        assert [a["payload"] for a in again] == [people["payload"], changes["payload"]]
        elsewhere = await get(f"/v1/management/people?within={rid[DESK]}", "wsadmin")
        assert [p["id"] for p in elsewhere["payload"]["items"]] == ["ann", "eve"]
