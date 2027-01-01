"""Web tests for `management`'s «register» at the public door: who may have an account registered,
what it takes, and what is told of one that is not here."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.access import IdentityAccess
from nora.app.api import build_public_door, grantable_kinds, public_operations, public_routes
from nora.domain.access_contract import Action, ResourceAddress
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.authentication import SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import MembershipState
from nora.people import RegisterOperations
from nora.people.app.identity_operations import RegisterAsked
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import resource_id
from nora.people.domain.member_lists import ListKey, MemberList
from nora.persons import Persons
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.web.v1 import build_door
from tests.web.management_desk import OPERATIONS, Gate, proved, said
from tests.web.test_management_reach_api import (
    FAMILY,
    HALL,
    NORTH,
    PHONE,
    SPACE,
    World,
    _allow,
    _h,
    _seeded,
)

UUID_SEEN, PHONE_SEEN = str(UUID(int=41)), "+15550109001"
ELSEWHERE = "+15550109555"


class Lists:
    def __init__(self) -> None:
        self.held: dict[ListKey, MemberList] = {}

    async def newest(self, asked: Collection[ListKey]) -> Mapping[ListKey, MemberList]:
        return {key: self.held[key] for key in asked if key in self.held}


@dataclass
class Desk:
    world: World
    client: Any
    services: ManagedServices
    registry: FakeIdentityRegistry
    lists: Lists

    async def ask(
        self, person: str, platform: str = "signal", native_id: str = PHONE_SEEN,
        where: ResourceAddress = NORTH, *, op: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, headers=_h(person), json={
            "id": op or str(uuid4()), "kind": "register", "platform": platform,
            "native_id": native_id, "resource": resource_id(where)})
        return response.status, await response.json()

    async def why(self, person: str, *asked: Any, **more: Any) -> tuple[str, str | None]:
        return said((await self.ask(person, *asked, **more))[1])

    async def read(self, person: str, op: str) -> dict[str, Any]:
        response = await self.client.get(f"{OPERATIONS}/{op}", headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body

    async def holder(self, native_id: str = PHONE_SEEN) -> str | None:
        found = await self.world.bindings.resolve("signal", native_id)
        return None if found is None else found.person_id


def _operations(world: World, services: ManagedServices) -> Any:
    return public_operations(
        bindings=world.bindings, sessions=world.sessions, statements=world.statements,
        fresh_proof_seconds=300,
        registrations=RegisterOperations(services=services, sessions=world.sessions))


@pytest.fixture
async def desk(aiohttp_client: Any, tmp_path: Path) -> Desk:
    """`members` may register people in the unit and has just proved it; so has `unitadmin`, who
    may not. The list of `NORTH` shows bob and one stranger."""
    world = await _seeded(tmp_path, bindings=Gate())
    for person in ("members", "unitadmin"):
        proved(world, person)
    lists, registry = Lists(), FakeIdentityRegistry()
    lists.held["signal", "sig-north"] = MemberList(
        frozenset({"bob", "alice"}), (frozenset({UUID_SEEN, PHONE_SEEN}),))
    services = ManagedServices(
        world.bindings, world.statements, world.grants, world.topology, registry,
        FakeLinkRequests(), member_lists=lists)
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions),
        operations=_operations(world, services), metrics=world.metrics,
        bindings=world.bindings, sessions=world.sessions))
    return Desk(world, client, services, registry, lists)


async def test_an_account_seen_in_a_room_becomes_an_identity_that_nothing_is_allowed(
    desk: Desk,
) -> None:
    op = str(uuid4())
    status, body = await desk.ask("members", op=op)
    assert (status, said(body)) == (200, ("complete", None)), body
    person = body["payload"]["subject"]
    # Every id the list has of it is theirs, the permanent one too.
    assert await desk.holder(PHONE_SEEN) == await desk.holder(UUID_SEEN) == person
    [held] = await desk.world.bindings.memberships_for(person)
    assert (held.scope.id, held.state) == ("signal/sig-north", MembershipState.MEMBER)
    assert not [one for one in desk.world.statements.statements
                if getattr(one.subject, "id", None) == person]
    assert person in desk.registry.identities  # and they can sign in

    read = await desk.read("members", op)
    assert (read["outcome"], read["payload"]) == ("ok", body["payload"])
    assert (await desk.read("unitadmin", op))["outcome"] == "nothing_found"


async def test_only_who_manages_members_there_may_and_the_rest_is_one_answer(desk: Desk) -> None:
    refused = ("denied", "not_allowed")
    assert await desk.why("unitadmin") == refused  # manages grants there, not members
    assert await desk.why("members", where=SPACE) == refused  # a server is no room
    proved(desk.world, "roomadmin")
    await desk.world.add(_allow("roomadmin", Action.MANAGE_MEMBERS, HALL))
    assert await desk.why("roomadmin") == refused  # manages members, elsewhere
    assert await desk.holder() is None

    op = str(uuid4())
    assert await desk.why("unitadmin", op=op) == refused
    await desk.world.add(_allow("unitadmin", Action.MANAGE_MEMBERS, NORTH))
    assert await desk.why("unitadmin", op=op) == refused  # its id is spent
    assert await desk.why("unitadmin") == ("complete", None)


async def test_a_right_that_was_taken_back_registers_nobody(desk: Desk) -> None:
    await desk.world.take(_allow("members", Action.MANAGE_MEMBERS, FAMILY))
    assert await desk.why("members") == ("denied", "not_allowed")
    assert await desk.holder() is None


async def test_without_a_fresh_proof_nothing_is_done_or_recorded(desk: Desk) -> None:
    sessions, held = desk.world.sessions.by_token, "token-members"
    sessions[held] = replace(sessions[held], proofs=(
        SessionProof(datetime.now(UTC) - timedelta(hours=1), second_factor=True),))
    op = str(uuid4())
    status, body = await desk.ask("members", op=op)
    assert (status, body["error"]) == (403, "fresh_proof_required")
    assert (await desk.read("members", op))["outcome"] == "nothing_found"
    assert await desk.holder() is None

    # Whoever has no strong proof at all is told so first, and the id stays theirs.
    del desk.world.sessions.strong["members"]
    assert await desk.why("members", op=op) == ("denied", "no_second_factor")
    proved(desk.world, "members")
    assert await desk.why("members", op=op) == ("complete", None)


@pytest.mark.parametrize(("caller", "status", "error"), [
    (Caller(CallerKind.PERSON, person_id="members", client_sign_in_id="generated"),
     403, "fresh_proof_required"),
    (Caller(CallerKind.MCP, person_id="members", client_sign_in_id="generated",
            kinds=frozenset({"management.register"})), 404, "not_found"),
])
async def test_no_client_sign_in_registers_anybody(
    desk: Desk, aiohttp_client: Any, caller: Caller, status: int, error: str,
) -> None:
    async def identify(_token: str) -> Caller:
        return caller

    operations = _operations(desk.world, desk.services)
    client = await aiohttp_client(build_door(
        routes=(), operations=operations, identify=identify, record=lambda *_: None,
        trace_id=lambda: None))
    desk.client = client
    got, body = await desk.ask("members")
    assert (got, body["error"]) == (status, error)
    assert await desk.holder() is None
    assert not any("management.register" in kinds for kinds in grantable_kinds(operations).values())
    if caller.outside:
        read = await client.get(f"{OPERATIONS}/{uuid4()}", headers=_h("members"))
        assert read.status == 404
        assert "register" not in await (await client.get(
            "/v1/contract", headers=_h("members"))).text()


async def test_the_same_again_is_answered_as_it_ended_and_another_account_is_a_conflict(
    desk: Desk,
) -> None:
    op = str(uuid4())
    _, first = await desk.ask("members", op=op)
    _, again = await desk.ask("members", op=op)
    assert again["payload"] == first["payload"]
    for other in (("signal", UUID_SEEN, NORTH), ("discord", PHONE_SEEN, NORTH),
                  ("signal", PHONE_SEEN, HALL)):
        assert await desk.why("members", *other, op=op) == ("rejected", "operation_conflict")
    assert len(desk.registry.identities) == 1


async def test_only_an_account_on_the_rooms_own_list_is_told_of(desk: Desk) -> None:
    await desk.world.person("away", "Away", Identifier("signal", "phone", ELSEWHERE))
    # One that somebody has elsewhere reads as one nobody has.
    unseen = [await desk.why("members", native_id=one) for one in (ELSEWHERE, "+15550100000")]
    assert unseen == [("rejected", "no_such_account")] * 2
    assert await desk.why("members", native_id=PHONE) == ("rejected", "already_registered")
    desk.lists.held.clear()
    status, body = await desk.ask("members")
    assert (status, body["outcome"]) == (503, "unavailable")  # nobody can tell who is there
    assert await desk.holder() is None


async def test_one_that_the_sign_in_service_did_not_hear_of_goes_on_when_sent_again(
    desk: Desk,
) -> None:
    op, desk.registry.down = str(uuid4()), True
    _, half = await desk.ask("members", op=op)
    assert said(half) == ("incomplete", None)
    assert (await desk.read("members", op))["payload"]["outcome"] == "incomplete"
    person = await desk.holder()
    assert half["payload"]["subject"] == person is not None
    desk.registry.down = False
    _, whole = await desk.ask("members", op=op)
    assert (said(whole), whole["payload"]["subject"]) == (("complete", None), person)


async def test_where_the_hosts_file_holds_the_people_it_is_refused_before_any_proof(
    desk: Desk, aiohttp_client: Any,
) -> None:
    desk.services.access = IdentityAccess.for_files(Persons({}, {}), desk.world.policy)
    desk.client = await aiohttp_client(build_public_door(
        routes=(), operations=_operations(desk.world, desk.services), metrics=desk.world.metrics,
        bindings=desk.world.bindings, sessions=desk.world.sessions))
    assert await desk.why("viewer") == ("rejected", "at_host")  # who has proved nothing
    assert await desk.why("members") == ("rejected", "at_host")
    assert await desk.holder() is None


async def test_a_journal_that_cannot_be_read_leaves_it_uncertain(desk: Desk) -> None:
    assert isinstance(desk.world.bindings, Gate)
    asked = RegisterAsked(uuid4(), "signal", PHONE_SEEN, resource_id(NORTH))
    caller = Caller(CallerKind.PERSON, person_id="members", session_id="sess-members")
    registrations = RegisterOperations(services=desk.services, sessions=desk.world.sessions)
    desk.world.bindings.journal_down = True
    assert (await registrations.submit(caller, asked)).outcome is OperationOutcome.UNCERTAIN
    desk.world.bindings.journal_down = False
    assert await desk.holder() is None
    assert (await registrations.submit(caller, asked)).outcome is OperationOutcome.COMPLETE
