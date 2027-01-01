"""«register» at the public door and «suspend» at the private one, over one Postgres: what each
leaves on record, and that somebody suspended is nobody at every door from the next question on."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.app.api import (
    build_private_door,
    build_public_door,
    public_operations,
    public_routes,
)
from nora.app.audience import RecordingRoster
from nora.app.operator_door import OperatorParts, operator_operations
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.managed import (
    OPERATOR_ACTOR,
    AccessQuestion,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.ports import Roster
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.obs.metrics import Metrics
from nora.people import RecordGrantStore, RegisterOperations, SuspendOperations
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.member_lists import SqlMemberLists
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import resource_id, scope_of
from nora.people.wire import file_services
from nora.persons import Persons
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.records import FakeRosterSource
from nora.testing.session_authority import FakeSessionAuthority
from nora.web.v1.services import Services, issue_service_credential
from tests.integration.test_management_reach import _register
from tests.web.test_management_reach_api import (
    CHANNEL,
    GUILD,
    NORTH,
    _h,
    policy_text,
)

TOKEN = "generated-operator-token"  # noqa: S105
OPERATOR = {"Authorization": f"Bearer {TOKEN}"}
OPERATIONS, SESSIONS = "/v1/management/operations", "/v1/management/sessions"
UUID_SEEN, PHONE_SEEN = str(UUID(int=41)), "+15550109001"
NORA_UUID, NORA_PHONE = str(UUID(int=42)), "+15550109002"
BOT_PHONE = "+15550109003"
CREDENTIAL, RECOGNISER = issue_service_credential()
SERVICE = ServiceRegistration(
    name="generated-service", contracts=frozenset({ContractName.MANAGEMENT}))


@dataclass
class Doors:
    engine: Any
    services: ManagedServices
    registry: FakeIdentityRegistry
    public: Any
    private: Any

    async def suspend(self, who: str, *, op: str = "", why: str = "asked for") -> dict[str, Any]:
        response = await self.private.post(OPERATIONS, headers=OPERATOR, json={
            "id": op or str(uuid4()), "kind": "suspend", "subject": who, "why": why})
        body: dict[str, Any] = await response.json()
        assert response.status == 200, body
        return body

    async def register(
        self, person: str, op: str, native_id: str = PHONE_SEEN,
    ) -> tuple[int, dict[str, Any]]:
        response = await self.public.post(OPERATIONS, headers=_h(person), json={
            "id": op, "kind": "register", "platform": "signal", "native_id": native_id,
            "resource": resource_id(NORTH)})
        return response.status, await response.json()

    async def journal(self, kind: str) -> list[Any]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(MANAGED_OPERATION).where(
                MANAGED_OPERATION.c.kind == kind))).all())

    async def may(self, person: str) -> Verdict:
        scope = scope_of(NORTH)
        assert scope is not None
        [found] = await self.services.authority.check_many(
            (AccessQuestion(scope, person, Action.VIEW),))
        return found.verdict


@pytest.fixture
async def doors(clean_pg_url: str, tmp_path: Path, aiohttp_client: Any) -> AsyncIterator[Doors]:
    """`keeper` manages members everywhere and has just proved it; `bob` may look at a room."""
    path = tmp_path / "policy.toml"
    path.write_text(policy_text(other_unit=False, second_space=False))
    policy = load_policy(path, channels=StaticChannelDirectory({GUILD: {CHANNEL: "hall"}}))
    engine, sessions = create_sql_engine(clean_pg_url), FakeSessionAuthority()
    bindings, registry = SqlBindingStore(engine), FakeIdentityRegistry()
    services = ManagedServices(
        bindings, SqlStatementRecord(engine), RecordGrantStore(engine),
        FileTopologySource(policy, keeps_rooms=True), registry, FakeLinkRequests(),
        member_lists=SqlMemberLists(engine))
    now = datetime.now(UTC)
    for person in ("keeper", "bob"):
        await _register(bindings, person, person.title())
        sessions.mint(f"token-{person}", PersonSession(
            f"sess-{person}", person, now, now + timedelta(days=1), ("passkey",),
            proofs=(SessionProof(now, second_factor=True),)))
        sessions.strong[person] = frozenset({"passkey"})
    seeded = await services.statements.change(add=(
        Statement(Identity("keeper"), Action.MANAGE_MEMBERS, NORTH, Effect.ALLOW, authored()),
        Statement(Identity("bob"), Action.VIEW, NORTH, Effect.ALLOW, authored()),
    ), operation_id=f"seed-{uuid4()}")
    assert seeded.status is OutcomeStatus.COMPLETE
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id="sig-north",
        roster=Roster(True, members=(frozenset({UUID_SEEN, PHONE_SEEN}),)), observed_at=now)
    theirs: dict[str, Any] = {"bindings": bindings, "sessions": sessions}
    public = await aiohttp_client(build_public_door(
        routes=public_routes(**theirs),
        operations=public_operations(
            **theirs, statements=services.statements, fresh_proof_seconds=300,
            registrations=RegisterOperations(services=services, sessions=sessions)),
        metrics=Metrics(), **theirs))
    private = await aiohttp_client(build_private_door(
        routes=(), operations=operator_operations(OperatorParts(
            suspensions=SuspendOperations(services=services))),
        metrics=Metrics(), token=TOKEN, services=Services([(SERVICE, RECOGNISER)])))
    try:
        yield Doors(engine, services, registry, public, private)
    finally:
        await engine.dispose()


async def test_a_registration_is_whole_on_record_and_found_again(doors: Doors) -> None:
    op, doors.registry.down = str(uuid4()), True
    _, half = await doors.register("keeper", op)
    assert half["outcome"] == "incomplete", half
    person = half["payload"]["subject"]
    doors.registry.down = False
    _, whole = await doors.register("keeper", op)
    assert (whole["outcome"], whole["payload"]["subject"]) == ("complete", person)
    _, again = await doors.register("keeper", op)
    assert again["payload"] == whole["payload"]

    bound = await doors.services.bindings.resolve("signal", UUID_SEEN)
    assert bound is not None and bound.person_id == person
    assert await doors.may(person) is Verdict.DENIED  # it allows nothing by itself
    [record] = await doors.journal("register_account")
    assert (record.actor, record.state) == ("keeper", "complete")
    read = await (await doors.public.get(f"{OPERATIONS}/{op}", headers=_h("keeper"))).json()
    assert read["payload"] == whole["payload"]
    # Now that they are somebody, the same account is not registered twice.
    _, taken = await doors.register("keeper", str(uuid4()))
    assert taken["payload"]["reason"] == "already_registered"
    assert (await doors.register("bob", str(uuid4())))[1]["payload"]["reason"] == "not_allowed"


async def test_noras_own_account_is_no_such_account_once_her_list_is_recorded(
    doors: Doors,
) -> None:
    """Also where a list from before still named her: the next read puts a new one in its place."""
    members = (frozenset({UUID_SEEN, PHONE_SEEN}), frozenset({NORA_UUID, NORA_PHONE}),
               frozenset({BOT_PHONE}))
    store, room = SqlRoomRosterStore(doors.engine), "sig-north"
    await store.record(platform="signal", conversation_id=room, roster=Roster(True, members),
                       observed_at=datetime.now(UTC))
    reads, key = SqlMemberLists(doors.engine), ("signal", room)
    assert members[1] in (await reads.newest({key}))[key].strangers
    await RecordingRoster(
        FakeRosterSource(groups={room: members}), store=store, metrics=Metrics(),
        own_ids=lambda _platform: frozenset({NORA_PHONE}),
    ).roster(conversation_id=room)
    assert set((await reads.newest({key}))[key].strangers) == {members[0], members[2]}

    for form in (NORA_PHONE, NORA_UUID):
        _, said = await doors.register("keeper", str(uuid4()), form)
        assert (said["outcome"], said["payload"]["reason"]) == ("rejected", "no_such_account")
        assert await doors.services.bindings.resolve("signal", form) is None
    for form in (PHONE_SEEN, BOT_PHONE):
        _, said = await doors.register("keeper", str(uuid4()), form)
        assert said["outcome"] == "complete", said


async def test_whoever_is_suspended_is_nobody_from_the_next_question_on(doors: Doors) -> None:
    assert (await doors.public.get(SESSIONS, headers=_h("bob"))).status == 200
    assert await doors.may("bob") is Verdict.ALLOWED
    op = str(uuid4())
    done = await doors.suspend("bob", op=op, why="moderation")
    assert (done["outcome"], done["payload"]["subject"]) == ("complete", "bob")
    assert "moderation" not in str(done)

    # Their session is still valid at the sign-in service: it is Nora's record that refuses.
    response = await doors.public.get(SESSIONS, headers=_h("bob"))
    assert (response.status, await response.json()) == (401, {"error": "unauthorized"})
    assert await doors.may("bob") is Verdict.DENIED
    assert (await doors.public.get(SESSIONS, headers=_h("keeper"))).status == 200
    [record] = await doors.journal("suspend_identity")
    assert (record.actor, record.state, record.snapshot["why"]) == (
        OPERATOR_ACTOR, "complete", "moderation")

    # One who manages is no exception, and acts on nothing any more.
    assert (await doors.suspend("keeper"))["outcome"] == "complete"
    assert (await doors.register("keeper", str(uuid4())))[0] == 401


async def test_a_suspension_sent_again_does_nothing_twice_and_another_is_a_conflict(
    doors: Doors,
) -> None:
    op = str(uuid4())
    first = await doors.suspend("bob", op=op)
    person = await doors.services.bindings.person("bob")
    assert person is not None
    assert (await doors.suspend("bob", op=op))["payload"] == first["payload"]
    assert await doors.services.bindings.person("bob") == person
    for other in ({"who": "keeper"}, {"who": "bob", "why": "another"}):
        said = await doors.suspend(**other, op=op)
        assert (said["outcome"], said["payload"]["reason"]) == ("rejected", "operation_conflict")
    assert await doors.services.bindings.person_lifecycle("keeper") is PersonLifecycle.ACTIVE
    response = await doors.private.get(f"{OPERATIONS}/{op}", headers=OPERATOR)
    read = await response.json()
    assert (read["outcome"], read["payload"]) == ("ok", first["payload"])
    unknown = await doors.private.get(f"{OPERATIONS}/{uuid4()}", headers=OPERATOR)
    assert (await unknown.json())["outcome"] == "nothing_found"


async def test_nobody_is_suspended_by_an_id_that_is_nobodys(doors: Doors) -> None:
    await _register(doors.services.bindings, "former", "Former")  # type: ignore[arg-type]
    merged = await doors.services.bindings.consolidate(survivor="bob", former="former")
    assert merged.status is OutcomeStatus.COMPLETE
    for who in ("nobody", "former"):  # a linked id tells nothing of whom it became
        said = await doors.suspend(who)
        assert (said["outcome"], said["payload"]["reason"]) == ("rejected", "no_such_subject")
    assert await doors.services.bindings.person_lifecycle("bob") is PersonLifecycle.ACTIVE


async def test_only_the_operator_suspends_and_the_public_door_does_not_know_the_kind(
    doors: Doors,
) -> None:
    body = {"id": str(uuid4()), "kind": "suspend", "subject": "bob", "why": "asked for"}
    service = {"Authorization": f"Bearer {CREDENTIAL}"}
    for caller, status in ((_h("keeper"), 401), ({}, 401), (service, 404)):
        assert (await doors.private.post(OPERATIONS, headers=caller, json=body)).status == status
    # Neither somebody who manages nor the operator's own credential finds it from outside.
    for caller, status in ((_h("keeper"), 400), (OPERATOR, 401)):
        assert (await doors.public.post(OPERATIONS, headers=caller, json=body)).status == status
    assert await doors.services.bindings.person_lifecycle("bob") is PersonLifecycle.ACTIVE
    assert not await doors.journal("suspend_identity")
    parts = OperatorParts(suspensions=SuspendOperations(services=doors.services))
    with pytest.raises(ValueError, match="public door serves only person routes"):
        build_public_door(
            routes=(), operations=operator_operations(parts), metrics=Metrics(),
            bindings=doors.services.bindings, sessions=FakeSessionAuthority())


async def test_where_the_hosts_file_holds_the_people_a_suspension_is_made_there(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(policy_text(other_unit=False, second_space=False))
    services = file_services(Persons({}, {}), load_policy(path))
    private = await aiohttp_client(build_private_door(
        routes=(), operations=operator_operations(OperatorParts(
            suspensions=SuspendOperations(services=services))), metrics=Metrics(), token=TOKEN))
    response = await private.post(OPERATIONS, headers=OPERATOR, json={
        "id": str(uuid4()), "kind": "suspend", "subject": "alice", "why": "asked for"})
    body = await response.json()
    assert (response.status, body["outcome"], body["payload"]["reason"]) == (
        200, "rejected", "at_host")
