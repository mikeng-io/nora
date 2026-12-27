"""A door over a database whose tables hold the rooms, as they will once Nora reads them, and the
requests that people who look after a place make at it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import sqlalchemy as sa

from nora.app.api import build_public_door, public_operations, public_routes
from nora.config_reload import LivePolicy
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
)
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccessQuestion,
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.resource_registry import (
    room_address,
    space_address,
    unit_address,
    workspace_address,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.registry_rows import SqlRegistryRecord
from nora.infra.sql.schema_managed import RESOURCE_CHANNEL_LISTING, RESOURCE_CHANNEL_OBSERVATION
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.obs.metrics import Metrics
from nora.people import (
    RegistryOperations,
    RegistryReads,
    SqlStatementReads,
    import_registry,
)
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import resource_id, scope_of
from nora.people.app.registry_policy import policy_from_rows
from nora.people.domain.member_lists import ListKey, MemberList
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.session_authority import FakeSessionAuthority
from tests.unit.registry_shape import (
    CLUB,
    DESK,
    LAB,
    OBSERVED,
    PEOPLE,
    POLICY,
    VOICE,
    directory,
    discovery,
    file_policy,
)

OPERATIONS = "/v1/management/operations"
HOME, FRIENDS, CLUBS = workspace_address("home"), unit_address("friends"), unit_address("club")
LABS = unit_address("lab-9")
CLUB_SERVER, LAB_SERVER = space_address("discord", CLUB), space_address("discord", LAB)
DESK_ROOM, VOICE_ROOM = room_address("discord", f"{CLUB}/{DESK}"), room_address(
    "discord", f"{CLUB}/{VOICE}")
TOPIC = room_address("discord", f"{CLUB}/100000000000001003")
KITCHEN = room_address("signal", "c2lnbmFsLWdyb3VwLXR3bw==")
TRAVEL = room_address("telegram", "-1001000000001")
BOARD = room_address("telegram", "-1001000000002")
MATCH = room_address("whatsapp", "120360000000000001@g.us")
NEW_GROUP = "120360000000000077@g.us"

#: Who looks after what. `top` holds what the first administrator does.
KEEPERS: Mapping[str, tuple[ResourceAddress, tuple[Action, ...]]] = {
    "top": (HOME, (Action.MANAGE_ROOMS, Action.MANAGE_GRANTS, Action.DELEGATE, Action.VIEW)),
    "clubber": (CLUBS, (Action.MANAGE_ROOMS,)),
    "desker": (DESK_ROOM, (Action.MANAGE_ROOMS,)),
    "granter": (CLUBS, (Action.MANAGE_GRANTS,)),
}


class Lists:
    """Member lists by platform and id."""

    def __init__(self) -> None:
        self.held: dict[ListKey, MemberList] = {}

    async def newest(self, asked: Collection[ListKey]) -> Mapping[ListKey, MemberList]:
        return {key: self.held[key] for key in asked if key in self.held}


class Grants(FakeGrantStore):
    """The grant store, whose next writes can fail."""

    away = False

    async def rebuild(self, registry: Any, statements: Any) -> Any:
        self.down = self.away
        try:
            return await super().rebuild(registry, statements)
        finally:
            self.down = False


def allow(person: str, action: Action, place: ResourceAddress,
          effect: Effect = Effect.ALLOW) -> Statement:
    return Statement(Identity(person), action, place, effect, authored())


@dataclass
class Desk:
    engine: Any
    client: Any
    services: ManagedServices
    record: SqlRegistryRecord
    operations: RegistryOperations
    sessions: FakeSessionAuthority
    identities: FakeIdentityRegistry
    lists: Lists
    grants: Grants
    policy: LivePolicy
    #: How often this process read the rows anew.
    rereads: list[int] = field(default_factory=list)

    async def reread(self) -> None:
        self.rereads.append(1)
        self.policy.swap(policy_from_rows(
            await self.record.read(), await self.services.statements.all_statements(),
            channels=self.policy.current._channels, discovery=self.policy.current._discovery))

    async def post(self, person: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, json=body, headers=_h(person))
        return response.status, await response.json()

    async def ask(self, person: str, kind: str, **told: Any) -> dict[str, Any]:
        """One request, about a place by its address and with the revision `person` reads there."""
        body: dict[str, Any] = {"id": told.pop("op", None) or str(uuid4()), "kind": kind, **told}
        place = body.get("subject")
        if isinstance(place, ResourceAddress):
            body["subject"] = resource_id(place)
            body.setdefault("revision", (
                await self.shown(person, place) or {}).get("revision", "unseen"))
        if isinstance(body.get("unit"), ResourceAddress):
            body["unit"] = resource_id(body["unit"])
        status, answer = await self.post(person, body)
        assert status in (200, 503), answer
        return answer

    async def shown(self, person: str, place: ResourceAddress | str) -> dict[str, Any] | None:
        named = place if isinstance(place, str) else resource_id(place)
        response = await self.client.get(f"/v1/management/resources/{named}", headers=_h(person))
        body = await response.json()
        return body["payload"]

    async def everything(self, person: str) -> dict[str, dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        path = "/v1/management/resources?limit=50"
        while True:
            page = (await (await self.client.get(path, headers=_h(person))).json())["payload"]
            if page is None:
                return items
            items |= {item["id"]: item for item in page["items"]}
            if page["next_cursor"] is None:
                return items
            path = f"/v1/management/resources?limit=50&cursor={page['next_cursor']}"

    async def may(self, person: str | None, action: Action, place: ResourceAddress) -> Verdict:
        scope = scope_of(place)
        assert scope is not None
        result, = await self.services.authority.check_many((AccessQuestion(scope, person, action),))
        return result.verdict

    async def give(self, *statements: Statement) -> None:
        out = await self.services.statements.change(add=statements, operation_id=str(uuid4()))
        assert out.status is OutcomeStatus.COMPLETE
        await self.reread()
        assert (await self.services.authority.publish()).status is OutcomeStatus.COMPLETE

    async def journaled(self) -> int:
        async with self.engine.connect() as conn:
            return await conn.scalar(sa.text("SELECT count(*) FROM managed_operation"))


def said(body: Mapping[str, Any]) -> tuple[str, str | None]:
    payload = body["payload"]
    return body["outcome"], None if payload is None else payload["reason"]


def _h(person: str) -> dict[str, str]:
    return {"Authorization": f"Bearer token-{person}"}


async def _person(services: ManagedServices, sessions: FakeSessionAuthority, person: str) -> None:
    await services.bindings.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person.title()),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", str(uuid4()))}),
            state=AccountState.BOUND))
    now = datetime.now(UTC)
    sessions.mint(f"token-{person}", PersonSession(
        session_id=f"sess-{person}", external_id=person, authenticated_at=now,
        expires_at=now + timedelta(days=1), methods=("code",),
        proofs=(SessionProof(now, second_factor=True),)))
    sessions.strong[person] = frozenset({"passkey"})


@asynccontextmanager
async def open_desk(
    url: str, folder: Path, serve: Any, *, by_rows: bool = True, policy: str = POLICY,
) -> AsyncIterator[Desk]:
    """The door over the imported registry. Without `by_rows` the host's file still holds it."""
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                sa.insert(RESOURCE_CHANNEL_OBSERVATION), [asdict(row) for row in OBSERVED])
            await conn.execute(sa.insert(RESOURCE_CHANNEL_LISTING), [
                {"guild_id": guild, "listed_at": datetime.now(UTC)} for guild in (CLUB, LAB)])
        file = file_policy(folder, policy)
        record, sessions, lists = SqlRegistryRecord(engine), FakeSessionAuthority(), Lists()
        assert await import_registry(record, file, OBSERVED, directory(), apply=True)
        held = LivePolicy(replace(file, _channels=directory(), _discovery=discovery()))
        grants, identities = Grants(), FakeIdentityRegistry()
        services = ManagedServices(
            SqlBindingStore(engine), SqlStatementRecord(engine), grants,
            FileTopologySource(held, keeps_rooms=True), identities, FakeLinkRequests())
        for person in (*PEOPLE, *KEEPERS):
            await _person(services, sessions, person)
        tools = {"weather": "Weather", "maps": "Maps", "trains": "Trains"}

        async def reread() -> None:
            await desk.reread()

        operations = RegistryOperations(
            services=services, sessions=sessions, record=record if by_rows else None,
            member_lists=lists, tool_servers=tools, reread=reread)
        door = build_public_door(
            routes=public_routes(
                bindings=services.bindings, sessions=sessions, topology=services.topology,
                authority=services.authority, statement_reads=SqlStatementReads(engine),
                statements=services.statements, registry=RegistryReads(
                    services.topology, services.bindings, services.statements,
                    record if by_rows else None, tools)),
            operations=public_operations(
                bindings=services.bindings, sessions=sessions, statements=services.statements,
                fresh_proof_seconds=300, registry=operations),
            metrics=Metrics(), bindings=services.bindings, sessions=sessions)
        desk = Desk(engine, await serve(door), services, record, operations, sessions,
                    identities, lists, grants, held)
        await services.statements.change(add=file.statements, operation_id="from-the-file")
        if not by_rows:
            await services.authority.publish()
        else:
            await desk.give(*(allow(person, action, place)
                              for person, (place, actions) in KEEPERS.items()
                              for action in actions))
        yield desk
    finally:
        await engine.dispose()
