"""An unlink takes the proofs that were added through the account, and never an administrator's
last one (`docs/design/web/sign-in.md#fresh-proof`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.authentication import HeldProof
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Actor, ActorKind, Operation, Target, TargetKind, Unlink
from nora.people import ManagedServices
from nora.people.domain.proofs import ALONE
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.statement_record import FakeStatementRecord

ADA, LOST, KEPT = "person-ada", "acct-lost", "acct-kept"
PHONE = Identifier("signal", "uuid", "sig-lost")
DAY = datetime(2026, 12, 1, tzinfo=UTC)


class _World:
    """Ada with two chat accounts, one of which she unlinks."""

    def __init__(self) -> None:
        self.bindings, self.registry = FakeBindingStore(), FakeIdentityRegistry()
        self.statements, self.proofs = FakeStatementRecord(), FakeProofAuthority()
        self.services = ManagedServices(
            self.bindings, self.statements, FakeGrantStore(), FakeTopologySource(),
            self.registry, FakeLinkRequests(), proofs=self.proofs)

    async def manage(self) -> Statement:
        given = Statement(Identity(ADA), Action.MANAGE_MEMBERS,
                          ResourceAddress(ResourceKind.UNIT, "family"), Effect.ALLOW, authored())
        await self.statements.change(operation_id="given", add=[given])
        return given

    def hold(self, name: str, account: str | None, *, day: int = 0, **more: Any) -> None:
        self.proofs.hold(HeldProof(
            name, "passkey", None, DAY + timedelta(days=day), account, **{"holder": ADA, **more}))

    async def held(self, holder: str = ADA) -> dict[str, str | None]:
        _, found = await self.proofs.held(holder)
        return {proof.id: proof.account for proof in found or ()}

    async def unlink(self) -> Outcome:
        person, account = await self.bindings.person(ADA), await self.bindings.record_for(
            account=PHONE)
        assert person is not None
        self.asked = Operation(
            operation_id="op-unlink", kind="unlink_account",
            actor=Actor(ActorKind.HOLDER, person_id=ADA, account=PHONE, proof_issuer="signal-cli"),
            target=Target(TargetKind.ACCOUNT, account=PHONE), payload=Unlink(ADA),
            observed_revisions={
                "identity": str(person.revision), "authority": "0",
                "ownership": str(account.revision if account is not None else 0)})
        return await self.services.registration.apply(self.asked)


@pytest.fixture
async def world() -> _World:
    made = _World()
    for account_id, value in ((LOST, PHONE.value), (KEPT, "sig-kept")):
        await made.bindings.register(
            person=ManagedPerson(ADA, PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                account_id=account_id, person_id=ADA, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", value)}),
                state=AccountState.BOUND))
    await made.registry.ensure_identity(external_id=ADA, traits={"social": True})
    return made


async def test_what_came_through_the_account_goes_and_the_rest_stays(world: _World) -> None:
    world.hold("lost", LOST)
    world.hold("unknown", None)
    world.hold("kept", KEPT)
    world.hold("alone", ALONE)
    outcome = await world.unlink()
    assert (outcome.status, outcome.detail) == (OutcomeStatus.COMPLETE, "")
    assert await world.held() == {"kept": KEPT, "alone": ALONE}


async def test_somebody_who_manages_nothing_loses_even_their_only_one(world: _World) -> None:
    world.hold("only", LOST)
    assert (await world.unlink()).detail == ""
    assert await world.held() == {}


async def test_an_administrators_only_one_stays_on_its_own_and_nothing_takes_it_later(
    world: _World,
) -> None:
    given = await world.manage()
    world.hold("only", LOST)
    outcome = await world.unlink()
    assert (outcome.status, outcome.detail) == (
        OutcomeStatus.COMPLETE, "last_proof_stays:only")
    assert await world.held() == {"only": ALONE}
    again = await world.services.registration.apply(world.asked)
    assert again.status is not OutcomeStatus.INCOMPLETE
    await world.statements.change(operation_id="taken", release=[given])
    await world.services.reconcile()
    assert await world.held() == {"only": ALONE}


async def test_of_an_administrators_two_the_newest_stays(world: _World) -> None:
    await world.manage()
    world.hold("old", LOST, day=1)
    world.hold("new", LOST, day=2)
    assert (await world.unlink()).detail == "last_proof_stays:new"
    assert await world.held() == {"new": ALONE}


async def test_an_older_proof_from_elsewhere_stays_before_a_newer_one_of_the_unlinked_account(
    world: _World,
) -> None:
    await world.manage()
    world.hold("owners", None, day=1)
    world.hold("intruders", LOST, day=2)
    assert (await world.unlink()).detail == "last_proof_stays:owners"
    assert await world.held() == {"owners": ALONE}


async def test_a_suspended_persons_proofs_go_as_well(world: _World) -> None:
    world.hold("lost", LOST)
    world.hold("kept", KEPT)
    await world.bindings.set_lifecycle(person_id=ADA, lifecycle=PersonLifecycle.SUSPENDED)
    assert (await world.unlink()).status is OutcomeStatus.COMPLETE
    assert await world.held() == {"kept": KEPT}


async def test_an_administrator_with_one_through_another_account_loses_this_one(
    world: _World,
) -> None:
    await world.manage()
    world.hold("lost", LOST)
    world.hold("kept", KEPT)
    assert (await world.unlink()).detail == ""
    assert await world.held() == {"kept": KEPT}


async def test_what_only_a_former_identity_holds_does_not_count_as_another(world: _World) -> None:
    await world.manage()
    world.bindings.aliases["ada-before"] = ADA
    world.hold("former", None, holder="ada-before")
    world.hold("only", LOST)
    assert (await world.unlink()).detail == "last_proof_stays:only"
    assert await world.held("ada-before") == {"former": None}


async def test_the_last_one_stays_when_management_actions_cannot_be_read(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.hold("only", LOST)

    async def _down() -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(world.statements, "all_statements", _down)
    assert (await world.unlink()).detail == "last_proof_stays:only"


async def test_with_the_proof_service_away_the_unlink_is_incomplete_and_finishes_later(
    world: _World,
) -> None:
    world.hold("lost", LOST)
    world.proofs.down = True
    assert (await world.unlink()).status is OutcomeStatus.INCOMPLETE
    assert await world.bindings.record_for(account=PHONE) is None  # the account is cut off
    assert await world.services.reconcile() == ()
    world.proofs.down = False
    (finished,) = await world.services.reconcile()
    assert (finished.operation_id, finished.state) == (
        "op-unlink", OperationJournalState.COMPLETE)
    assert await world.held() == {}


async def test_the_lock_that_sign_in_shares_is_free_while_the_proof_service_is_asked(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.hold("lost", LOST)
    seen: list[bool] = []
    asked = world.proofs.remove

    async def _remove(external_id: str, proof_id: str) -> Outcome:
        seen.append(world.bindings._mutation_lock.locked())
        return await asked(external_id, proof_id)

    monkeypatch.setattr(world.proofs, "remove", _remove)
    await world.unlink()
    assert seen == [False]
