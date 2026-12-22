"""Integration test: the public door over real Postgres and the pinned Keto serves `management`
`resources` and `statements`, each administrator seeing exactly their part."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest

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
    HOME,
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

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
PART = {
    "wsadmin": {HOME, FAMILY, WORK, NORTH, SOUTH, DESK, SPACE, HALL, SIDE},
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
                    assert {item["id"] for item in items} == {rid[a] for a in part}, person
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
