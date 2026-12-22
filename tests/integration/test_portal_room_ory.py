"""A portal room against real Keto and Postgres, managed identity: its holder reaches it only
while allowed `direct`, nobody else ever, nothing can be granted on it, and a `direct` granted
after start works at once. Generated placeholders."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import NAMESPACE_DNS, uuid4, uuid5

import aiohttp
import pytest

from nora.access import IdentityAccess
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.adapters.keto_grant_store import KetoGrantStore
from nora.people.app.managed_authority import AuthorityService
from nora.testing.managed import FakeIdentityRegistry, FakeTopologySource
from tests.integration.managed_ory import keto_module as keto_module
from tests.unit.test_portal_room import (
    ADA,
    ADMIN,
    BEN,
    GROUP,
    PRIMARY,
    WORKSPACE,
    assert_managed_portal_access,
)

pytestmark = pytest.mark.integration


async def _register(bindings: SqlBindingStore, person: str) -> None:
    out = await bindings.register(
        person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier(
                "signal", "uuid", str(uuid5(NAMESPACE_DNS, f"portal.{person}")))}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE


async def test_only_the_holder_allowed_direct_reaches_their_portal_room_in_keto(
    clean_pg_url, keto_module,
):
    engine = create_sql_engine(clean_pg_url)
    try:
        bindings, statements = SqlBindingStore(engine), SqlStatementRecord(engine)
        for person in (ADA, BEN, ADMIN):
            await _register(bindings, person)
        topology = FakeTopologySource(
            rooms={room_scope_id("signal", GROUP): (PRIMARY, False)},
            units={PRIMARY: WORKSPACE}, workspaces={WORKSPACE}, primary_unit=PRIMARY,
        )
        async with aiohttp.ClientSession() as http:
            read_url, write_url = keto_module
            grants = KetoGrantStore(KetoClient(http, read_url=read_url, write_url=write_url))
            authority = AuthorityService(bindings, statements, grants, topology)
            access = IdentityAccess(bindings=bindings, authority=authority, topology=topology,
                                    registry=FakeIdentityRegistry())
            await assert_managed_portal_access(SimpleNamespace(
                statements=statements, authority=authority, access=access))
    finally:
        await engine.dispose()
