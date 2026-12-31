"""`social_read` where the managed identity service holds the people: the tool names them, scopes
them and finds their recorded items through it, and reads nobody who is off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.social_stream import SocialItem
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.social_choice_store import social_store
from nora.obs.metrics import Metrics
from nora.people.app.managed import ManagedServices
from nora.policy import load_policy
from nora.testing import FakeRecordStore, FakeRosterSource
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import SinkSender
from tests.infra.social_units import give_posts_to

NOW = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)
PERSON, FORMER, PHONE = "generated-person", "generated-former", "+85290000170"
ROOM = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room"))


async def _registered(bindings: Any, registry: Any, person: str, phone: str) -> None:
    await bindings.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name="Generated Global"),
        account=ManagedAccount(f"account-{person}", person, "signal",
                               frozenset({Identifier("signal", "phone", phone)}),
                               AccountState.BOUND),
        membership=ManagedMembership(person, ROOM, MembershipState.MEMBER, "generated"))
    await registry.ensure_identity(
        external_id=person, traits={"display_name": person, "social": True})


@pytest.fixture
async def world(clean_pg_url, tmp_path):
    bindings, registry = FakeBindingStore(), FakeIdentityRegistry()
    await _registered(bindings, registry, PERSON, PHONE)
    await _registered(bindings, registry, FORMER, "+85290000171")
    await bindings.consolidate(survivor=PERSON, former=FORMER)
    await bindings.set_scoped_name(
        person_id=PERSON, scope=ROOM, nickname="Generated Nick", operation_id="generated-nick"
    )
    statements = FakeStatementRecord()
    services = ManagedServices(
        bindings,
        statements,
        FakeGrantStore(),
        FakeTopologySource(rooms={ROOM.id: ("generated-unit", False)}, units={"generated-unit"}),
        registry,
        FakeLinkRequests(),
    )
    await statements.change(
        add=(
            Statement(
                Identity(PERSON),
                Action.VIEW,
                await services.topology.address_of(ROOM),
                Effect.ALLOW,
                authored(),
            ),
        ),
        operation_id="generated-view",
    )
    await services.authority.publish()
    access = services.access
    engine = create_sql_engine(clean_pg_url)
    store = social_store(engine, access.persons_view(), access.live_social_off)
    for person in (PERSON, FORMER):
        await store.insert_item(
            SocialItem(
                network="instagram",
                item_id=f"item-{person}",
                account="10000001",
                kind="post",
                taken_at=NOW - timedelta(hours=1),
                expires_at=None,
                caption=f"by {person}",
                alt_text=None,
                media=(),
            ),
            person=person,
            origin="poll",
            seen_at=NOW,
        )
    await give_posts_to(engine, "generated-unit")
    (tmp_path / "policy.toml").write_text(
        '[[conversations]]\nplatform = "signal"\nid = "generated-room"\n'
        'label = "Generated Room"\nunit = "generated-unit"\npersons = "*"\n'
    )
    policy = load_policy(tmp_path / "policy.toml")
    tools = build_tools(
        deps=ToolDeps(
            turn=TurnDeps(
                store=FakeRecordStore(),
                conversation_id="generated-room",
                conversation_type="group",
                persons=access.persons_view(),
                deliverer=SinkSender(),
                metrics=Metrics(),
                room=Room(
                    platform="signal",
                    conversation_id="generated-room",
                    access=access,
                    roster_source=FakeRosterSource(
                        groups={"generated-room": (frozenset({PHONE}),)}
                    ),
                ),
            ),
            collaborators=ToolCollaborators(
                memory=MemoryDeps(
                    lineage=LineagePolicy.from_policy(policy, access=access, mode="on")
                ),
                social_web=SocialWebDeps(social_items=store),
                runtime=RuntimeDeps(clock=lambda: NOW),
            ),
        ),
    )
    try:
        yield {t.tool_name: t for t in tools}["social_read"]._tool_func, registry
    finally:
        await engine.dispose()


async def test_a_managed_person_is_read_by_their_name_here_under_every_id(world) -> None:
    social_read, _ = world
    got = await social_read(person="Generated Nick", interval="2026-12-01/2026-12-02")
    assert got["status"] == "ok"
    assert {(i["by"], i["caption"]) for i in got["items"]} == {
        ("Generated Nick", f"by {PERSON}"), ("Generated Nick", f"by {FORMER}")}


async def test_off_reads_nothing_and_an_outage_is_unavailable(world) -> None:
    social_read, registry = world
    await registry.set_social(external_id=PERSON, enabled=False)
    asked = {"person": "Generated Nick", "interval": "2026-12-01/2026-12-02"}
    assert (await social_read(**asked))["status"] == "nothing_found"
    registry.down = True
    assert (await social_read(**asked))["status"] == "unavailable"
