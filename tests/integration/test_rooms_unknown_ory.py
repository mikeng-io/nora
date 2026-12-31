"""Integration test: two processes over one Postgres, of which only the running Nora knows a
Discord server's channels (`docs/design/identity/access.md`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.managed import AccessQuestion, Outcome, OutcomeStatus, Verdict
from nora.domain.management import (
    AccessChange,
    Actor,
    ActorKind,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.infra.sql.account_links import SqlLinkRequests
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import RecordGrantStore
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.recognition_leave import LeaveUnitErasure
from nora.people.app.managed import ManagedServices
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing.managed_registry import FakeIdentityRegistry
from tests.unit.test_link_publication import (
    ACCT_I,
    ACCT_R,
    NOW,
    PERSON_A,
    PERSON_B,
    _approved,
    _person,
)
from tests.web.test_management_reach_api import (
    CHANNEL,
    FAMILY,
    GUILD,
    HALL,
    NORTH,
    SPACE,
    policy_text,
)

pytestmark = pytest.mark.integration

HALL_ROOM = Scope(ScopeKind.ROOM, f"discord/{GUILD}/{CHANNEL}")
NORTH_ROOM = Scope(ScopeKind.ROOM, "signal/sig-north")


class _Erased:
    """What leaving a unit erased."""

    def __init__(self) -> None:
        self.units: list[str | None] = []

    async def erase(self, _conn: object, _ids: object, *, unit: str | None) -> None:
        self.units.append(unit)


@dataclass
class World:
    nora: ManagedServices
    door: ManagedServices
    #: What Discord lists of each server; one that is not here could not be listed.
    listed: dict[str, dict[str, str]]
    erased: _Erased

    async def may(self, person: str, room: Scope) -> Verdict:
        asked = AccessQuestion(room, person, Action.VIEW)
        return (await self.nora.authority.check_many((asked,)))[0].verdict


def _access(kind: str, person: str, room: Scope) -> Operation:
    return Operation(
        f"op-{uuid4()}", kind, Actor(ActorKind.OPERATOR, person_id=PERSON_A, scope=room),
        Target(TargetKind.SCOPE, scope=room),
        AccessChange(Effect.ALLOW, Identity(person), frozenset({Action.VIEW})),
        {"authority": "unversioned"})


@pytest.fixture
async def world(
    clean_pg_url: str, tmp_path: Path,
) -> AsyncIterator[World]:
    """Person A manages grants in the unit and may view its hall, a channel."""
    path = tmp_path / "policy.toml"
    path.write_text(policy_text(other_unit=False, second_space=False))
    listed = {GUILD: {CHANNEL: "hall"}}
    erased, registry = _Erased(), FakeIdentityRegistry()
    engines = [create_sql_engine(clean_pg_url) for _ in range(2)]
    def _process(engine: AsyncEngine, topology: FileTopologySource) -> ManagedServices:
        return ManagedServices(
            SqlBindingStore(engine, membership_left=LeaveUnitErasure(topology, (erased,))),
            SqlStatementRecord(engine),
            RecordGrantStore(engine), topology, registry, SqlLinkRequests(engine))

    nora = _process(engines[0], FileTopologySource(
        load_policy(path, channels=StaticChannelDirectory(listed)), keeps_rooms=True))
    # As `nora public-door` reads the policy: with no listing of any server.
    door = _process(engines[1], FileTopologySource(load_policy(path)))
    await _person(nora.bindings, registry, PERSON_A, ACCT_I)
    await _person(nora.bindings, registry, PERSON_B, ACCT_R)
    seeded = await nora.statements.change(add=(
        Statement(Identity(PERSON_A), Action.MANAGE_GRANTS, FAMILY, Effect.ALLOW, authored()),
        Statement(Identity(PERSON_A), Action.VIEW, HALL, Effect.ALLOW, authored()),
        Statement(Identity(PERSON_B), Action.VIEW, NORTH, Effect.ALLOW, authored()),
        Statement(Identity(PERSON_B), Action.SPEAK, SPACE, Effect.ALLOW, authored()),
    ), operation_id=f"seed-{uuid4()}")
    assert seeded.status is OutcomeStatus.COMPLETE
    yield World(nora, door, listed, erased)
    for engine in engines:
        await engine.dispose()


async def test_a_grant_at_the_door_holds_in_nora_at_once_and_takes_no_channel_away(
    world: World,
) -> None:
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.DENIED
    answer = await world.door.authority.apply(_access("grant_access", PERSON_A, NORTH_ROOM))
    assert answer.status is OutcomeStatus.COMPLETE
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.ALLOWED
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED


async def test_a_link_at_the_door_holds_in_nora_at_once_and_takes_no_channel_away(
    world: World,
) -> None:
    await _approved(world.door.publication, world.door.links)
    answer = await world.door.publication.commit("synthetic-request", now=NOW)
    assert answer.status is OutcomeStatus.COMPLETE
    assert not await world.nora.bindings.identity_held(PERSON_A)
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.ALLOWED  # brought by the other


async def test_leaving_a_room_at_the_door_erases_nothing_while_a_channel_is_still_held(
    world: World,
) -> None:
    for room in (HALL_ROOM, NORTH_ROOM):
        given = await world.nora.authority.apply(_access("grant_access", PERSON_A, room))
        assert given.status is OutcomeStatus.COMPLETE
    taken = await world.door.authority.apply(_access("revoke_access", PERSON_A, NORTH_ROOM))
    assert (taken.status, taken.detail) == (OutcomeStatus.INCOMPLETE, "rooms-unknown")
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.DENIED  # at once: only the list waits
    await world.nora.reconcile()
    assert world.erased.units == []  # still in the unit, through the channel

    left = await world.nora.authority.apply(_access("revoke_access", PERSON_A, HALL_ROOM))
    assert left.status is OutcomeStatus.COMPLETE
    assert world.erased.units == ["family"]


async def test_a_channel_the_door_cannot_list_is_unavailable_there_and_never_absent(
    world: World,
) -> None:
    answers: list[Outcome] = [
        await process.authority.apply(_access(
            "grant_access", PERSON_B, Scope(ScopeKind.ROOM, f"discord/{GUILD}/{channel}")))
        for process, channel in ((world.door, CHANNEL), (world.nora, "300000000000000099"))]
    assert [(a.status, a.detail) for a in answers] == [
        (OutcomeStatus.UNAVAILABLE, "rooms-unknown"), (OutcomeStatus.DENIED, "unknown-scope")]


async def test_nora_answers_from_what_she_last_saw_while_discord_is_away(world: World) -> None:
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED
    world.listed.clear()
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED
