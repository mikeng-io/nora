"""One door over a seeded world for the tests of `management`'s «grant» and «retract», and what
breaks behind it on request."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest

from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.documents_service import room_label
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
)
from nora.domain.api import Caller, CallerKind, OperationAnswer
from nora.domain.authentication import HeldProof, SessionProof
from nora.domain.managed import (
    AccessQuestion,
    OperationJournalState,
    OperationRecord,
    Outcome,
    Verdict,
    complete,
    unavailable,
)
from nora.people import GrantOperations
from nora.people.app.grant_operations import StatementAsked
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import scope_of
from nora.people.app.session_operations import ManagementOperation, journal_id
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.web.test_management_reach_api import (
    ADMINS,
    World,
    _getter,
    _h,
    _seeded,
    ids_of,
)

OPERATIONS = "/v1/management/operations"
NOTHING = "nothing"


class Registry(FakeIdentityRegistry):
    """Ends the sessions the door knows, unless it is `away`."""

    def __init__(self, sessions: FakeSessionAuthority) -> None:
        super().__init__()
        self._live = sessions
        self.away = False

    async def drop_sessions(self, *, external_id: str) -> Outcome:
        if self.away:
            return unavailable("away")
        for session in tuple(self._live.by_token.values()):
            if session.external_id == external_id:
                self._live.end(session.session_id)
        return complete()


class Gate(FakeBindingStore):
    """Tells who asks for the gate every change to access takes, and can lose the journal."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: asyncio.Queue[None] = asyncio.Queue()
        self.journal_down = False
        self.held = False

    @asynccontextmanager
    async def mutation(self) -> AsyncIterator[None]:
        self.asked.put_nowait(None)
        async with super().mutation():
            self.held = True
            try:
                yield
            finally:
                self.held = False

    async def operation(self, operation_id: str) -> Any:
        if self.journal_down:
            raise RuntimeError(f"journal down for {operation_id}")
        return await super().operation(operation_id)


class Record(FakeStatementRecord):
    """Nora's record, whose next changes can be lost, or wait to be let through."""

    lose = 0

    def __init__(self) -> None:
        super().__init__()
        self.let_through = asyncio.Event()
        self.let_through.set()

    async def change(self, **changed: Any) -> Outcome:
        await self.let_through.wait()
        if self.lose:
            self.lose -= 1
            raise RuntimeError("statement timeout")
        return await super().change(**changed)


@dataclass
class Desk:
    """One door over a seeded world, and the requests a manager makes at it."""

    world: World
    client: Any
    grants: GrantOperations
    registry: Registry
    rid: dict[ResourceAddress, str] = field(default_factory=dict)

    async def revision(self, person: str, subject: str, place: ResourceAddress) -> str:
        """What `person` reads as the revision of `subject` on `place`, as the web app does."""
        body = await _getter(self.client)(
            f"/v1/management/statements?resource={self.rid[place]}&limit=50", person)
        for item in (body["payload"] or {"items": []})["items"]:
            if (item["subject"] if subject == "anyone" else (
                    item["subject"] != "anyone" and item["subject"]["id"])) == subject:
                return str(item["revision"])
        return NOTHING

    async def post(self, person: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, json=body, headers=_h(person))
        return response.status, await response.json()

    async def ask(
        self, person: str, kind: str, effect: str, subject: str, actions: str,
        place: ResourceAddress | str, *, revision: str | None = None, op: str | None = None,
        **more: Any,
    ) -> dict[str, Any]:
        if revision is None:
            revision = (NOTHING if isinstance(place, str)
                        else await self.revision(person, subject, place))
        _, body = await self.post(person, {
            "id": op or str(uuid4()), "kind": kind, "effect": effect, "subject": subject,
            "actions": actions.split(), "revision": revision,
            "resource": place if isinstance(place, str) else self.rid[place], **more})
        return body

    async def may(self, person: str | None, action: Action, place: ResourceAddress) -> Verdict:
        scope = scope_of(place)
        assert scope is not None
        result, = await self.world.authority.check_many((AccessQuestion(scope, person, action),))
        return result.verdict

    def loses(self, changes: int) -> None:
        assert isinstance(self.world.statements, Record)
        self.world.statements.lose = changes

    async def left_open(
        self, person: str, kind: str, subject: str, action: Action, place: ResourceAddress,
    ) -> str:
        """A change by `person` as a release that wrote step by step left it: in the journal, and
        not on record. Its id is what they had sent."""
        op, scope = uuid4(), scope_of(place)
        assert scope is not None
        await self.world.bindings.record_operation(OperationRecord(
            journal_id(person, op), kind, OperationJournalState.PENDING,
            MappingProxyType({"record": "pending", "publish": "pending"}), actor=person,
            snapshot=MappingProxyType({
                "kind": kind, "effect": "allow", "subject": subject, "actions": [action.value],
                "target_scope": {"kind": scope.kind.value, "id": scope.id}})))
        return str(op)

    async def submit(
        self, person: str, asked: StatementAsked,
    ) -> OperationAnswer[ManagementOperation]:
        """What the operation itself answers, past the door."""
        return await self.grants.submit(
            Caller(CallerKind.PERSON, person_id=person, session_id=f"sess-{person}"), asked)

    def stands(self, person: str, action: Action, place: ResourceAddress,
               effect: Effect = Effect.ALLOW) -> bool:
        return Statement(Identity(person), action, place, effect, authored()) \
            in self.world.statements.statements


def said(body: dict[str, Any]) -> tuple[str, str | None]:
    payload = body["payload"]
    assert payload is None or payload["outcome"] == body["outcome"]
    return body["outcome"], None if payload is None else payload["reason"]


def proved(world: World, person: str, *, second_factor: bool = True) -> None:
    token = f"token-{person}"
    world.sessions.by_token[token] = replace(
        world.sessions.by_token[token],
        proofs=(SessionProof(datetime.now(UTC), second_factor=second_factor),))
    if second_factor:
        world.sessions.strong[person] = frozenset({"passkey"})
        world.proofs.hold(HeldProof(
            f"key-{person}", "passkey", "A word of theirs", datetime.now(UTC), holder=person))


@pytest.fixture
async def desk(aiohttp_client: Any, tmp_path: Path) -> Desk:
    world = await _seeded(tmp_path, bindings=Gate(), statements=Record())
    await world.person("second", "Second")
    for person in (*ADMINS, "members", "second"):
        proved(world, person)
    registry = Registry(world.sessions)
    services = ManagedServices(
        world.bindings, world.statements, world.grants, world.topology,
        registry, FakeLinkRequests(), proofs=world.proofs)
    world.authority = services.authority
    grants = GrantOperations(services=services, sessions=world.sessions)
    door = build_public_door(
        routes=public_routes(
            bindings=world.bindings, sessions=world.sessions, topology=world.topology,
            authority=world.authority, statement_reads=world.reads,
            roster_services=world.services, room_label=functools.partial(
                room_label, world.policy)),
        operations=public_operations(
            bindings=world.bindings, sessions=world.sessions, statements=world.statements,
            fresh_proof_seconds=300, grants=grants),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions)
    client = await aiohttp_client(door)
    return Desk(world, client, grants, registry, await ids_of(_getter(client)))
