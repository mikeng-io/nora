"""The shared contract of `FirstAccountStore`, over real Postgres and the fake.

The rules are the port's own docstring and `docs/design/identity/linking.md`, «The first account».
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.first_account import CLAIM_FIRST_ACCOUNT, FIRST_ACCOUNT_WAIT, where_id
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.managed_ports import BindingStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.testing.managed import FakeBindingStore

UUID_ID = Identifier("signal", "uuid", "synthetic-uuid")
PHONE = Identifier("signal", "phone", "+15550100001")
OTHER = Identifier("signal", "uuid", "synthetic-other")


@pytest.fixture(params=["memory", "sql"])
async def store(request: Any, clean_pg_url: str) -> AsyncIterator[Any]:
    if request.param == "memory":
        made = FakeBindingStore()
        made.people["owner"] = ManagedPerson("owner", PersonLifecycle.ACTIVE)
        yield made
        return
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("INSERT INTO managed_person (person_id) VALUES ('owner')")
        yield SqlBindingStore(engine)
    finally:
        await engine.dispose()


def _account(person: str, *identifiers: Identifier, account_id: str = "") -> ManagedAccount:
    return ManagedAccount(account_id or str(uuid4()), person, "signal", frozenset(identifiers),
                          AccountState.BOUND)


def _record(account: ManagedAccount, name: str = "claim-1") -> OperationRecord:
    return OperationRecord(
        name, CLAIM_FIRST_ACCOUNT, OperationJournalState.COMPLETE, MappingProxyType({}),
        outcome="complete", actor="owner", snapshot=MappingProxyType(
            {"account_id": account.account_id, "person_id": "owner"}))


async def _held(store: BindingStore, person: str, *identifiers: Identifier) -> ManagedAccount:
    await store.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE),
        account=_account(person, *identifiers))
    found = await store.record_for(account=identifiers[0])
    assert found is not None
    return found


async def test_a_claim_moves_the_account_and_leaves_no_alias(store: BindingStore) -> None:
    account = await _held(store, "stranger", UUID_ID)
    taken = replace(account, identifiers=account.identifiers | {PHONE}, label="Synthetic")
    done = await store.claim_account(person_id="owner", account=taken, record=_record(account))
    assert done.status is OutcomeStatus.COMPLETE
    now = await store.record_for(account=PHONE)
    assert now is not None and now == await store.record_for(account=UUID_ID)
    assert (now.person_id, now.account_id, now.label) == (
        "owner", account.account_id, "Synthetic")
    assert now.revision > account.revision, "a session of the former holder may outlive the move"
    assert await store.accounts_for("stranger") == ()
    # The two stay two people: an alias would hand the claimer everything the other one said.
    assert await store.identity_ids("owner") == ("owner",)
    assert await store.identity_ids("stranger") == ("stranger",)
    assert [claim.operation_id for claim in await store.claims()] == ["claim-1"]


async def test_an_account_nobody_ever_registered_is_made_by_the_claim(store: BindingStore) -> None:
    fresh = _account("owner", UUID_ID, PHONE)
    done = await store.claim_account(person_id="owner", account=fresh, record=_record(fresh))
    assert done.status is OutcomeStatus.COMPLETE
    [account] = await store.bound_accounts(("owner",))
    assert (account.account_id, account.identifiers) == (fresh.account_id, fresh.identifiers)


async def test_the_same_claim_again_changes_nothing_and_another_one_under_its_id_is_a_conflict(
        store: BindingStore) -> None:
    account = await _held(store, "stranger", UUID_ID)
    await store.claim_account(person_id="owner", account=account, record=_record(account))
    first = await store.record_for(account=UUID_ID)
    again = await store.claim_account(
        person_id="owner", account=account, record=_record(account))
    assert again.status is OutcomeStatus.COMPLETE
    assert await store.record_for(account=UUID_ID) == first
    with pytest.raises(OperationConflictError):
        await store.claim_account(
            person_id="owner", account=account, record=_record(_account("owner", OTHER)))


async def test_a_claim_that_no_longer_fits_changes_and_records_nothing(
        store: BindingStore) -> None:
    account = await _held(store, "stranger", UUID_ID)
    elsewhere = await _held(store, "third", OTHER)

    async def refused(person: str, asked: ManagedAccount) -> str:
        done = await store.claim_account(person_id=person, account=asked, record=_record(asked))
        assert done.status is OutcomeStatus.DENIED
        return done.detail

    assert await refused("nobody", account) == "person-changed"
    stale = replace(account, revision=account.revision + 1)
    assert await refused("owner", stale) == "account-changed"
    both = replace(account, identifiers=frozenset({UUID_ID, OTHER}))
    assert await refused("owner", both) == "account-changed"
    assert await refused("owner", _account("owner", UUID_ID)) == "account-changed"
    assert await refused("third", account) == "account-held"
    await store.set_lifecycle(person_id="owner", lifecycle=PersonLifecycle.SUSPENDED)
    assert await refused("owner", account) == "person-changed"
    assert await store.record_for(account=UUID_ID) == account
    assert await store.record_for(account=OTHER) == elsewhere
    assert await store.claims() == ()


async def test_accounts_are_named_by_any_identifier_also_once_they_were_unlinked(
        store: BindingStore) -> None:
    first = await _held(store, "stranger", UUID_ID)
    second = await _held(store, "third", OTHER)
    await store.revoke_binding(account=OTHER)
    found = await store.accounts_naming({UUID_ID, PHONE, OTHER})
    assert {(a.account_id, a.state) for a in found} == {
        (first.account_id, AccountState.BOUND), (second.account_id, AccountState.REVOKED)}
    assert await store.accounts_naming({PHONE}) == ()
    assert await store.accounts_naming(()) == ()


async def test_another_account_may_be_the_same_where_it_is_known_by_other_kinds_alone(
        store: BindingStore) -> None:
    by_uuid, by_phone = _account("owner", UUID_ID), _account("owner", PHONE)
    assert not await store.known_otherwise(by_uuid)
    held = await _held(store, "third", OTHER)
    assert not await store.known_otherwise(by_uuid), "another uuid is another account"
    assert await store.known_otherwise(by_phone)
    assert not await store.known_otherwise(_account("owner", UUID_ID, PHONE))
    assert not await store.known_otherwise(held), "an account stood in its own way"
    elsewhere = ManagedAccount(str(uuid4()), "owner", "whatsapp", frozenset(
        {Identifier("whatsapp", "phone", PHONE.value)}), AccountState.BOUND)
    assert not await store.known_otherwise(elsewhere)
    await store.revoke_binding(account=OTHER)
    assert await store.known_otherwise(by_phone), "an unlinked account keeps its addresses"


async def test_only_waits_are_read_and_the_answered_ones_left_out_where_asked(
        store: BindingStore) -> None:
    def record(name: str, kind: str, state: OperationJournalState) -> OperationRecord:
        return OperationRecord(name, kind, state, MappingProxyType({}),
                               snapshot=MappingProxyType({"of": name}))

    pending, done = OperationJournalState.PENDING, OperationJournalState.COMPLETE
    for one in (record("asked", FIRST_ACCOUNT_WAIT, pending),
                record("answered", FIRST_ACCOUNT_WAIT, pending),
                record(where_id("answered"), "synthetic", done),
                record("ended", FIRST_ACCOUNT_WAIT, done),
                record("another", "synthetic", pending)):
        await store.record_operation(one)
    assert [one.operation_id for one in await store.waits()] == ["asked", "answered"]
    [left] = await store.waits(untold=True)
    assert (left.operation_id, dict(left.snapshot)) == ("asked", {"of": "asked"})


async def test_an_unlinked_account_is_bound_again_by_a_claim(store: BindingStore) -> None:
    await _held(store, "stranger", UUID_ID)
    await store.revoke_binding(account=UUID_ID)
    [revoked] = await store.accounts_naming({UUID_ID})
    done = await store.claim_account(person_id="owner", account=revoked, record=_record(revoked))
    assert done.status is OutcomeStatus.COMPLETE
    assert [a.account_id for a in await store.bound_accounts(("owner",))] == [revoked.account_id]


async def test_arrivals_are_how_somebody_was_registered_and_each_sign_in_and_nothing_else(
        store: BindingStore) -> None:
    def said(name: str, kind: str, detail: str = "", **snapshot: Any) -> OperationRecord:
        return OperationRecord(name, kind, OperationJournalState.COMPLETE, MappingProxyType({}),
                               detail=detail, snapshot=MappingProxyType(snapshot))

    for record in (
        said("1", "observe_account", "stranger"), said("2", "observe_account", "third"),
        said("3", "register_account", person_id="stranger"),
        said("4", "authentication-session", binding={"person_id": "stranger"}),
        said("5", "authentication-session", binding={"person_id": "third"}),
        said("6", "update_profile", "stranger", target_person="stranger"),
    ):
        await store.record_operation(record)
    assert {r.operation_id for r in await store.arrivals_of("stranger")} == {"1", "3", "4"}


async def test_two_claims_at_once_give_one_account_to_one_person(clean_pg_url: str) -> None:
    engines = [create_sql_engine(clean_pg_url) for _ in range(2)]
    try:
        async with engines[0].begin() as conn:
            await conn.exec_driver_sql(
                "INSERT INTO managed_person (person_id) VALUES ('owner'), ('second')")
        one, two = (SqlBindingStore(engine) for engine in engines)
        account = await _held(one, "stranger", UUID_ID)
        done = await asyncio.gather(*(
            store.claim_account(person_id=person, account=account, record=_record(account, person))
            for store, person in ((one, "owner"), (two, "second"))))
        assert sorted(one.status.value for one in done) == ["complete", "denied"]
        assert len(await one.bound_accounts(("owner", "second"))) == 1
        assert len(await one.claims()) == 1
    finally:
        for engine in engines:
            await engine.dispose()
