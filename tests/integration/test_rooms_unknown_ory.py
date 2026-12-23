"""Integration test: two processes over one Postgres and the pinned Keto, of which only the running
Nora knows a Discord server's channels (`docs/design/identity/access.md` «Two records»)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import aiohttp
import pytest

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
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.account_links import SqlLinkRequests
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import KetoGrantStore
from nora.people.adapters.file_backend import FileTopologySource
from nora.people.adapters.recognition_leave import LeaveUnitErasure
from nora.people.app.managed import ManagedServices
from nora.policy import load_policy
from nora.testing.managed_registry import FakeIdentityRegistry
from tests.integration.managed_ory import keto_module as keto_module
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


class _Discord:
    """Nora's channel directory, which Discord may not answer."""

    away = False

    def guild_channels(self, *, guild_id: str) -> Mapping[str, str] | None:
        return None if self.away else {CHANNEL: "hall"}

    def parent_channel(self, *, channel_id: str) -> str | None:
        return None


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
    discord: _Discord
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
    clean_pg_url: str, keto_module: tuple[str, str], tmp_path: Path,
) -> AsyncIterator[World]:
    """Person A manages grants in the unit and may view its hall, a channel."""
    path = tmp_path / "policy.toml"
    path.write_text(policy_text(other_unit=False, second_space=False))
    discord, erased, registry = _Discord(), _Erased(), FakeIdentityRegistry()
    engines = [create_sql_engine(clean_pg_url) for _ in range(2)]
    async with aiohttp.ClientSession() as http:
        def _process(engine: object, topology: FileTopologySource) -> ManagedServices:
            return ManagedServices(
                SqlBindingStore(engine, membership_left=LeaveUnitErasure(topology, (erased,))),
                SqlStatementRecord(engine),
                KetoGrantStore(KetoClient(
                    http, read_url=keto_module[0], write_url=keto_module[1])),
                topology, registry, SqlLinkRequests(engine))

        nora = _process(engines[0], FileTopologySource(
            load_policy(path, channels=discord), keeps_rooms=True))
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
        assert (await nora.authority.publish()).status is OutcomeStatus.COMPLETE
        yield World(nora, door, discord, erased)
    for engine in engines:
        await engine.dispose()


async def test_a_grant_at_the_door_takes_no_channel_away_and_nora_finishes_it(world: World) -> None:
    given = _access("grant_access", PERSON_A, NORTH_ROOM)
    answer = await world.door.authority.apply(given)
    assert (answer.status, answer.detail) == (OutcomeStatus.INCOMPLETE, "rooms-unknown")
    record = await world.door.bindings.operation(given.operation_id)
    assert record is not None
    assert dict(record.steps) == {"record": "done", "binding": "done", "publish": "pending"}
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.DENIED  # not in force yet

    assert given.operation_id in {done.operation_id for done in await world.nora.reconcile()}
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.ALLOWED
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED


async def test_a_link_at_the_door_takes_no_channel_away_and_nora_finishes_it(world: World) -> None:
    await _approved(world.door.publication, world.door.links)
    answer = await world.door.publication.commit("synthetic-request", now=NOW)
    assert (answer.status, answer.detail) == (OutcomeStatus.UNAVAILABLE, "rooms-unknown")
    assert await world.nora.bindings.identity_held(PERSON_A)  # neither identity acts meanwhile

    await world.nora.reconcile()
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
    assert await world.may(PERSON_A, NORTH_ROOM) is not Verdict.ALLOWED  # blocked at once
    await world.nora.reconcile()
    assert await world.may(PERSON_A, NORTH_ROOM) is Verdict.DENIED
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


async def test_nora_publishes_what_she_last_saw_while_discord_is_away(world: World) -> None:
    world.discord.away = True
    assert (await world.nora.authority.publish()).status is OutcomeStatus.COMPLETE
    assert await world.may(PERSON_A, HALL_ROOM) is Verdict.ALLOWED
