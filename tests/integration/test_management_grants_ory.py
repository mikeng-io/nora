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
from nora.domain.api import Caller, CallerKind, OperationAnswer, OperationOutcome
from nora.domain.authentication import PersonSession
from nora.domain.changes import Change, management_notice
from nora.domain.managed import AccessQuestion, OutcomeStatus, Verdict
from nora.domain.managed_ports import SubjectsAsked
from nora.domain.resource_registry import INSTANCE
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
    NORTH,
    SOUTH,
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

    async def submit(
        self, person: str, kind: str, effect: Effect, subject: Subject,
        actions: Sequence[Action], place: ResourceAddress, *, revision: str = NOTHING_STANDS,
        confirmed: bool = False,
    ) -> OperationAnswer[ManagementOperation]:
        return await self.grants.submit(
            Caller(CallerKind.PERSON, person_id=person, session_id=f"sess-{person}"),
            StatementAsked(uuid4(), kind, effect, subject, frozenset(actions),
                           resource_id(place), revision, confirmed))

    async def ask(self, *asked: Any, **more: Any) -> ManagementOperation:
        answer = await self.submit(*asked, **more)
        assert answer.payload is not None, answer
        return answer.payload

    async def seen(self, person: str, subject: Subject, place: ResourceAddress) -> str:
        """The revision `person` reads there, as the refusal of another one names it."""
        refused = await self.ask(
            person, "retract", Effect.ALLOW, subject,
            (Action.DELEGATE if place == INSTANCE else Action.VIEW,), place, revision="unseen")
        assert refused.reason == "stale_revision" and refused.revision is not None
        return refused.revision

    async def read_back(self, person: str, done: ManagementOperation) -> OperationOutcome:
        read = await self.grants.get(
            Caller(CallerKind.PERSON, person_id=person, session_id=f"sess-{person}"),
            operation_id=str(done.id))
        assert read.payload is not None
        return read.payload.outcome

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
    channels: StaticChannelDirectory | None = None,
) -> AsyncIterator[Side]:
    """With `channels` the running Nora; without, a process as `nora public-door` builds it."""
    path = tmp / f"policy-{uuid4().hex[:6]}.toml"
    path.write_text(policy_text(other_unit=False, second_space=False))
    policy = load_policy(path) if channels is None else load_policy(path, channels=channels)
    engine = create_sql_engine(url)
    try:
        async with aiohttp.ClientSession() as http:
            keto = _Keto(http, read_url=urls[0], write_url=urls[1])
            services = ManagedServices(
                SqlBindingStore(engine), SqlStatementRecord(engine), KetoGrantStore(keto),
                FileTopologySource(policy, keeps_rooms=channels is not None),
                FakeIdentityRegistry(), FakeLinkRequests())
            yield Side(engine, keto, services, GrantOperations(
                services=services, sessions=sessions))
    finally:
        await engine.dispose()


@pytest.fixture
async def sides(
    clean_pg_url: str, keto_module: tuple[str, str], tmp_path: Path,
) -> AsyncIterator[tuple[Side, Side]]:
    """The door and Nora. `first` holds every management action on the workspace, `other` may
    manage grants on the unit, and bob may see a room and a channel, where anyone may speak."""
    sessions = FakeSessionAuthority()
    async with _side(clean_pg_url, keto_module, tmp_path, sessions) as door, _side(
            clean_pg_url, keto_module, tmp_path, sessions,
            StaticChannelDirectory({GUILD: {CHANNEL: "hall"}})) as nora:
        for person in PEOPLE:
            bindings = nora.services.bindings
            assert isinstance(bindings, SqlBindingStore)
            await _register(bindings, person, person.title())
            sessions.mint(f"token-{person}", PersonSession(
                f"sess-{person}", person, NOW, NOW + timedelta(days=1), ("passkey",)))
        sessions.strong |= dict.fromkeys(("first", "other"), frozenset({"passkey"}))

        def allow(person: str, action: Action, place: ResourceAddress) -> Statement:
            return Statement(Identity(person), action, place, Effect.ALLOW, authored())

        seeded = await nora.services.statements.change(add=(
            *(allow("first", action, INSTANCE) for action in (
                Action.DELEGATE, Action.MANAGE_GRANTS, Action.MANAGE_MEMBERS)),
            allow("other", Action.MANAGE_GRANTS, FAMILY), allow("bob", Action.VIEW, HALL),
            allow("bob", Action.VIEW, SOUTH),
            Statement(ANYONE, Action.SPEAK, HALL, Effect.ALLOW, authored()),
        ), operation_id=f"seed-{uuid4()}")
        assert seeded.status is OutcomeStatus.COMPLETE
        assert (await nora.services.authority.publish()).status is OutcomeStatus.COMPLETE
        yield door, nora


async def test_what_the_door_changes_nora_puts_in_force_and_no_channel_loses_anybody(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    bob = Identity("bob")
    given = await door.ask("other", "grant", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK), NORTH)
    assert (given.outcome, given.revision) == (OperationOutcome.INCOMPLETE, None)
    assert given.recorded_at is not None
    assert await nora.may("bob", Action.SPEAK, NORTH) is Verdict.DENIED  # not in force yet
    opened = await door.ask("other", "grant", Effect.ALLOW, ANYONE, (Action.VIEW,), NORTH)
    assert opened.outcome is OperationOutcome.INCOMPLETE
    # The door cannot list the server's channels, and takes nobody out of them.
    assert await nora.may("bob", Action.VIEW, HALL) is Verdict.ALLOWED
    assert await nora.may(None, Action.SPEAK, HALL) is Verdict.ALLOWED
    await nora.services.authority.reconcile()
    assert await door.read_back("other", given) is OperationOutcome.COMPLETE
    assert await nora.may("bob", Action.SPEAK, NORTH) is Verdict.ALLOWED

    taken = await door.ask(
        "other", "retract", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK), NORTH,
        revision=await door.seen("other", bob, NORTH))
    assert (taken.outcome, taken.still) == (OperationOutcome.INCOMPLETE, None)
    # Bob waits for her, and so does the next change of his; anybody else's does not.
    assert await nora.may("bob", Action.SPEAK, NORTH) is Verdict.UNAVAILABLE
    again = await door.submit("other", "grant", Effect.ALLOW, bob, (Action.SPEAK,), SOUTH,
                              revision=await door.seen("other", bob, SOUTH))
    assert again.outcome is OperationOutcome.UNAVAILABLE
    own = await door.ask("other", "grant", Effect.ALLOW, Identity("other"), (Action.VIEW,), SOUTH)
    assert own.outcome is OperationOutcome.INCOMPLETE
    await nora.services.authority.reconcile()
    assert await nora.may("bob", Action.SPEAK, NORTH) is Verdict.DENIED
    assert await nora.may("bob", Action.VIEW, NORTH) is Verdict.ALLOWED  # as anyone may
    async with nora.engine.connect() as conn:
        actors = (await conn.execute(sa.select(MANAGED_OPERATION.c.actor).where(
            MANAGED_OPERATION.c.kind.in_(["grant_access", "revoke_access"])))).scalars().all()
    assert len(actors) > 3 and set(actors) == {"other"}


async def test_a_process_that_knows_every_room_finishes_at_once_and_says_what_still_stands(
    sides: tuple[Side, Side],
) -> None:
    _, nora = sides
    bob = Identity("bob")
    given = await nora.ask("first", "grant", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK), HALL,
                           revision=await nora.seen("first", bob, HALL))
    assert given.outcome is OperationOutcome.COMPLETE and given.revision is not None
    taken = await nora.ask("other", "retract", Effect.ALLOW, bob, (Action.VIEW, Action.SPEAK),
                           HALL, revision=await nora.seen("other", bob, HALL))
    assert (taken.outcome, taken.still) == (OperationOutcome.COMPLETE, ("speak",))
    assert await nora.may("bob", Action.VIEW, HALL) is Verdict.DENIED
    changes = await SqlStatementReads(nora.engine).changes_of(
        SubjectsAsked(places={HALL: frozenset(Action)}, person=bob), before=None, skip=0, limit=2)
    # The journal of the real operation tells who took it back, and that both rows were one act.
    assert [(c.given, c.by) for c in changes] == [(False, Identity("other"))] * 2
    assert len({c.operation_id for c in changes}) == 1


def _lose_the_next_change(side: Side) -> None:
    """The journal keeps the change; the statements do not get it."""
    record, whole = side.services.statements, side.services.statements.change

    async def lost(**_: Any) -> Any:
        record.change = whole  # type: ignore[method-assign]
        raise RuntimeError("statement timeout")

    record.change = lost  # type: ignore[method-assign]


async def test_the_last_delegate_survives_an_unfinished_earlier_removal(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    other, first = Identity("other"), Identity("first")
    added = await nora.services.statements.change(add=(
        Statement(other, Action.DELEGATE, INSTANCE, Effect.ALLOW, authored()),
    ), operation_id=f"seed-{uuid4()}")
    assert added.status is OutcomeStatus.COMPLETE
    assert (await nora.services.authority.publish()).status is OutcomeStatus.COMPLETE

    async def leave(who: Identity) -> ManagementOperation:
        return await door.ask("other", "retract", Effect.ALLOW, who, (Action.DELEGATE,), INSTANCE,
                              revision=await door.seen("other", who, INSTANCE), confirmed=True)

    seen = await door.seen("other", first, INSTANCE)
    _lose_the_next_change(door)
    lost = await door.ask("other", "retract", Effect.ALLOW, first, (Action.DELEGATE,), INSTANCE,
                          revision=seen)
    assert lost.outcome is OperationOutcome.INCOMPLETE
    assert (await leave(other)).reason == "last_administrator"
    await nora.services.authority.reconcile()
    assert await nora.may("other", Action.DELEGATE, FAMILY) is Verdict.ALLOWED
    assert await nora.may("first", Action.DELEGATE, FAMILY) is Verdict.DENIED


async def test_an_unfinished_removal_is_not_undone_by_somebody_who_never_saw_it(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    bob = Identity("bob")
    await nora.ask("first", "grant", Effect.ALLOW, bob, (Action.VIEW,), NORTH)
    seen = await door.seen("first", bob, NORTH)
    _lose_the_next_change(nora)
    taken = await nora.ask("first", "retract", Effect.ALLOW, bob, (Action.VIEW,), NORTH,
                           revision=seen)
    assert taken.outcome is OperationOutcome.INCOMPLETE
    given = await door.ask("other", "grant", Effect.ALLOW, bob, (Action.VIEW,), NORTH,
                           revision=seen)
    assert given.reason == "stale_revision"
    await nora.services.authority.reconcile()
    assert await door.read_back("first", taken) is OperationOutcome.COMPLETE
    assert await nora.may("bob", Action.VIEW, NORTH) is Verdict.DENIED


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
        assert given.outcome is OperationOutcome.INCOMPLETE
        expected = management_notice("changes", "people", "statements", "subjects", resource=NORTH,
                                     actions=(Action.SPEAK, Action.VIEW))
        assert await asyncio.wait_for(heard.changes.get(), 10) == expected
        await nora.services.authority.reconcile()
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
    assert await why("other", "grant", allow, bob, (Action.VIEW,), INSTANCE) == "not_allowed"
    assert await why("other", "grant", allow, other, (Action.DELEGATE,), FAMILY) == "not_allowed"
    assert await why("first", "grant", allow, bob, (Action.DELEGATE,), FAMILY) == (
        "subject_without_second_factor")
    assert await why("other", "grant", allow, Identity("ghost"), (Action.VIEW,), NORTH) == (
        "no_such_subject")
    seen = await door.ask("first", "retract", allow, first, (Action.DELEGATE,), INSTANCE)
    assert seen.reason == "stale_revision" and seen.revision is not None
    assert await why("first", "grant", allow, first, (Action.DELEGATE,), FAMILY) == (
        "own_management")
    assert await why("first", "retract", allow, first, (Action.DELEGATE,), INSTANCE,
                     revision=seen.revision, confirmed=True) == "last_administrator"


async def test_two_administrators_in_two_processes_do_not_overwrite_each_other_unseen(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    bob = Identity("bob")
    for _ in range(3):
        now = await door.seen("other", bob, NORTH)
        kind = "grant" if now == NOTHING_STANDS else "retract"
        answers = await asyncio.gather(
            door.ask("other", kind, Effect.ALLOW, bob, (Action.VIEW,), NORTH, revision=now),
            nora.ask("first", kind, Effect.ALLOW, bob, (Action.VIEW,), NORTH, revision=now))
        assert sorted(a.reason or "" for a in answers) == ["", "stale_revision"]
        assert OperationOutcome.UNAVAILABLE not in {a.outcome for a in answers}
        await nora.services.authority.reconcile()


async def test_a_publish_lost_on_the_way_is_incomplete_and_nora_finishes_it(
    sides: tuple[Side, Side],
) -> None:
    door, nora = sides
    bob = Identity("bob")
    nora.keto.lost = True
    half = await nora.ask("other", "grant", Effect.DENY, bob, (Action.VIEW,), HALL,
                          revision=await nora.seen("other", bob, HALL))
    assert half.outcome is OperationOutcome.INCOMPLETE
    # The old allow still stands in Keto, and nobody is let in on it meanwhile.
    assert await nora.may("bob", Action.VIEW, HALL) is Verdict.UNAVAILABLE
    nora.keto.lost = False
    await nora.services.authority.reconcile()
    assert await nora.may("bob", Action.VIEW, HALL) is Verdict.DENIED
    assert await door.read_back("other", half) is OperationOutcome.COMPLETE
