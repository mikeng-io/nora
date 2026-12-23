"""Integration test: «grant» and «retract» over real Postgres and the pinned Keto, asked at the
public door while Nora runs beside it as a process of her own: two engines, two grant stores."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    Subject,
    authored,
)
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.authentication import PersonSession
from nora.domain.changes import Change, statement_change
from nora.domain.managed import AccessQuestion, OutcomeStatus, Verdict
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.changes import ChangeListener
from nora.infra.sql.engine import create_sql_engine, listen_dsn
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import GrantOperations, KetoGrantStore, SqlStatementReads
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.app.grant_operations import StatementAsked
from nora.people.app.managed import ManagedServices
from nora.people.app.management_reach import NOTHING_STANDS, resource_id, scope_of
from nora.people.app.session_operations import ManagementOperation
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.managed_registry import FakeIdentityRegistry, FakeLinkRequests
from nora.testing.session_authority import FakeSessionAuthority
from tests.integration.managed_ory import keto_module as keto_module
from tests.integration.test_management_reach_ory import _register
from tests.web.test_management_reach_api import (
    CHANNEL,
    FAMILY,
    GUILD,
    HALL,
    HOME,
    NORTH,
    policy_text,
)

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
PEOPLE = ("first", "other", "bob")


class _Keto(KetoClient):
    """The real client, whose next writes can be lost on the way."""

    lost = False

    async def patch_tuples(self, *, inserts: Any = (), deletes: Any = ()) -> Any:
        if self.lost:
            raise aiohttp.ClientConnectionError("lost")
        return await super().patch_tuples(inserts=inserts, deletes=deletes)


@dataclass
class Side:
    """One process: its own engine, its own grant store."""

    engine: Any
    keto: _Keto
    services: ManagedServices
    grants: GrantOperations

    async def ask(
        self, person: str, kind: str, effect: Effect, subject: Subject,
        actions: Sequence[Action], place: ResourceAddress, *, revision: str = NOTHING_STANDS,
        confirmed: bool = False,
    ) -> ManagementOperation:
        answer = await self.grants.submit(
            Caller(CallerKind.PERSON, person_id=person, session_id=f"sess-{person}"),
            StatementAsked(uuid4(), kind, effect, subject, frozenset(actions),
                           resource_id(place), revision, confirmed))
        assert answer.payload is not None, answer
        return answer.payload

    async def may(
        self, person: str | None, action: Action, place: ResourceAddress,
    ) -> Verdict:
        scope = scope_of(place)
        assert scope is not None
        result, = await self.services.authority.check_many(
            (AccessQuestion(scope, person, action),))
        return result.verdict


@asynccontextmanager
async def _side(
    url: str, urls: tuple[str, str], tmp: Path, sessions: FakeSessionAuthority,
) -> AsyncIterator[Side]:
    path = tmp / f"policy-{uuid4().hex[:6]}.toml"
    path.write_text(policy_text(other_unit=False, second_space=False))
    policy = load_policy(path, channels=StaticChannelDirectory({GUILD: {CHANNEL: "hall"}}))
    engine = create_sql_engine(url)
    try:
        async with aiohttp.ClientSession() as http:
            keto = _Keto(http, read_url=urls[0], write_url=urls[1])
            services = ManagedServices(
                SqlBindingStore(engine), SqlStatementRecord(engine), KetoGrantStore(keto),
                FileTopologySource(policy), FakeIdentityRegistry(), FakeLinkRequests())
            yield Side(engine, keto, services, GrantOperations(
                services=services, reads=SqlStatementReads(engine), sessions=sessions))
    finally:
        await engine.dispose()


@pytest.fixture
async def sides(
    clean_pg_url: str, keto_module: tuple[str, str], tmp_path: Path,
) -> AsyncIterator[tuple[Side, Side]]:
    """The door and Nora. `first` holds every management action on the workspace, `other` may
    manage grants on the unit, and bob may see one of its rooms."""
    sessions = FakeSessionAuthority()
    async with _side(clean_pg_url, keto_module, tmp_path, sessions) as door, _side(
            clean_pg_url, keto_module, tmp_path, sessions) as nora:
        for person in PEOPLE:
            bindings = nora.services.bindings
            assert isinstance(bindings, SqlBindingStore)
            await _register(bindings, person, person.title())
            sessions.mint(f"token-{person}", PersonSession(
                f"sess-{person}", person, NOW, NOW + timedelta(days=1), ("passkey",)))
        sessions.second_factors.update({"first", "other"})

        def allow(person: str, action: Action, place: ResourceAddress) -> Statement:
            return Statement(Identity(person), action, place, Effect.ALLOW, authored())

        seeded = await nora.services.statements.change(add=(
            *(allow("first", action, HOME) for action in (
                Action.DELEGATE, Action.MANAGE_GRANTS, Action.MANAGE_MEMBERS)),
            allow("other", Action.MANAGE_GRANTS, FAMILY), allow("bob", Action.VIEW, HALL),
        ), operation_id=f"seed-{uuid4()}")
        assert seeded.status is OutcomeStatus.COMPLETE
        assert (await nora.services.authority.publish()).status is OutcomeStatus.COMPLETE
        yield door, nora


async def test_what_the_door_changes_holds_in_nora_and_says_who_asked(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    bob = Identity("bob")
    given = await door.ask("other", "grant", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK), NORTH)
    assert given.outcome is OperationOutcome.COMPLETE and given.recorded_at is not None
    assert await nora.may("bob", Action.SPEAK, NORTH) is Verdict.ALLOWED
    opened = await door.ask("other", "grant", Effect.ALLOW, ANYONE, (Action.VIEW,), NORTH)
    assert opened.outcome is OperationOutcome.COMPLETE
    assert given.revision is not None
    taken = await door.ask(
        "other", "retract", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK), NORTH,
        revision=given.revision)
    assert (taken.outcome, taken.still) == (OperationOutcome.COMPLETE, ("view",))
    assert await nora.may("bob", Action.SPEAK, NORTH) is Verdict.DENIED
    async with nora.engine.connect() as conn:
        actors = (await conn.execute(sa.select(MANAGED_OPERATION.c.actor).where(
            MANAGED_OPERATION.c.kind.in_(["grant_access", "revoke_access"])))).scalars().all()
    assert actors == ["other"] * 3


class _Heard:
    """What a listening connection hears."""

    def __init__(self) -> None:
        self.changes: asyncio.Queue[Change] = asyncio.Queue()
        self.on = asyncio.Event()

    def received(self, change: Change) -> None:
        self.changes.put_nowait(change)

    def missed(self) -> None:
        raise AssertionError("a notice nobody can read")

    def listening(self, on: bool) -> None:
        if on:
            self.on.set()


async def test_a_change_is_told_when_it_is_written_and_when_it_is_in_force_and_only_then(
    sides: tuple[Side, Side], clean_pg_url: str,
) -> None:
    door, nora = sides
    heard, bob = _Heard(), Identity("bob")
    listener = ChangeListener(
        listen_dsn(clean_pg_url), heard, health_interval=30, health_timeout=10, backoff=(1.0,))
    await listener.start()
    try:
        await asyncio.wait_for(heard.on.wait(), 10)
        held = Statement(bob, Action.VIEW, HALL, Effect.ALLOW, authored())
        # Written again and taken back where it never stood: nothing changed, so nothing is told.
        await nora.services.statements.change(
            add=(held,), release=(replace(held, resource=NORTH),), operation_id="same")
        given = await door.ask(
            "other", "grant", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK), NORTH)
        assert given.outcome is OperationOutcome.COMPLETE
        expected = statement_change(NORTH, (Action.SPEAK, Action.VIEW))
        for _ in range(2):
            assert await asyncio.wait_for(heard.changes.get(), 10) == expected
        assert heard.changes.empty()
    finally:
        await listener.close()


async def test_the_refusals_hold_against_the_real_stores(sides: tuple[Side, Side]) -> None:
    door, _ = sides
    bob, first, other = Identity("bob"), Identity("first"), Identity("other")

    async def why(*asked: Any, **more: Any) -> str | None:
        return (await door.ask(*asked, **more)).reason

    allow = Effect.ALLOW
    assert await why("other", "grant", allow, bob, (Action.VIEW,), HOME) == "not_allowed"
    assert await why("other", "grant", allow, other, (Action.DELEGATE,), FAMILY) == "not_allowed"
    assert await why("first", "grant", allow, bob, (Action.DELEGATE,), FAMILY) == (
        "subject_without_second_factor")
    assert await why("other", "grant", allow, Identity("ghost"), (Action.VIEW,), NORTH) == (
        "no_such_subject")
    seen = await door.ask("first", "retract", allow, first, (Action.DELEGATE,), HOME)
    assert seen.reason == "stale_revision" and seen.revision is not None
    assert await why("first", "grant", allow, first, (Action.DELEGATE,), FAMILY) == (
        "own_management")
    assert await why("first", "retract", allow, first, (Action.DELEGATE,), HOME,
                     revision=seen.revision, confirmed=True) == "last_administrator"


async def test_two_administrators_in_two_processes_do_not_overwrite_each_other_unseen(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    bob = Identity("bob")
    for _ in range(3):
        now = (await door.ask("other", "grant", Effect.ALLOW, bob, (Action.VIEW,), NORTH,
                              revision="unseen")).revision
        assert now is not None
        kind = "grant" if now == NOTHING_STANDS else "retract"
        answers = await asyncio.gather(
            door.ask("other", kind, Effect.ALLOW, bob, (Action.VIEW,), NORTH, revision=now),
            nora.ask("first", kind, Effect.ALLOW, bob, (Action.VIEW,), NORTH, revision=now))
        assert sorted(a.reason or "" for a in answers) == ["", "stale_revision"]


async def test_a_publish_lost_on_the_way_is_incomplete_and_nora_finishes_it(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    door.keto.lost = True
    half = await door.ask("other", "grant", Effect.DENY, Identity("bob"), (Action.VIEW,), HALL,
                          revision=(await door.ask(
                              "other", "grant", Effect.DENY, Identity("bob"), (Action.VIEW,), HALL,
                          )).revision or "")
    assert half.outcome is OperationOutcome.INCOMPLETE
    # The old allow still stands in Keto, and nobody is let in on it meanwhile.
    assert await nora.may("bob", Action.VIEW, HALL) is Verdict.UNAVAILABLE
    await nora.services.authority.reconcile()
    assert await nora.may("bob", Action.VIEW, HALL) is Verdict.DENIED
    read = await door.grants.get(
        Caller(CallerKind.PERSON, person_id="other", session_id="sess-other"),
        operation_id=str(half.id))
    assert read.payload is not None and read.payload.outcome is OperationOutcome.COMPLETE
