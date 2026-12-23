"""What an ending of all of somebody's client sign-ins leaves behind in Postgres: a clean-up owed
to the issuer, tried until it is done, and a notice to their own pages."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.authentication import Approval, ClientSignIn
from nora.domain.changes import CHANGES_CHANNEL, decode_change, own_change
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    PersonLifecycle,
    complete,
    unavailable,
)
from nora.infra.sql.engine import connect_listener, create_sql_engine, listen_dsn
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.people.adapters.client_sign_in_endings import client_sign_ins_ended
from nora.people.app.client_sign_in_cleanup import ClientSignInCleanup


@dataclass
class _Issuer:
    held: dict[str, list[ClientSignIn]] = field(default_factory=dict)
    down: bool = False

    def approve(self, person: str, name: str, ended: int) -> None:
        self.held.setdefault(person, []).append(
            ClientSignIn(Approval(name, "a client", ended), datetime(2026, 12, 20, tzinfo=UTC)))

    def names(self, person: str) -> list[str]:
        return [item.approval.sign_in_id for item in self.held.get(person, [])]

    async def client_sign_ins(self, *, subject: str) -> tuple[Outcome, Any]:
        if self.down:
            return unavailable("down"), None
        return complete(), tuple(self.held.get(subject, ()))

    async def end_client_sign_in(self, *, sign_in_id: str) -> Outcome:
        for person, items in self.held.items():
            self.held[person] = [i for i in items if i.approval.sign_in_id != sign_in_id]
        return complete()


@pytest.fixture
async def store(clean_pg_url: str) -> AsyncIterator[SqlBindingStore]:
    engine = create_sql_engine(clean_pg_url)
    store = SqlBindingStore(engine, sign_ins_ended=client_sign_ins_ended)
    for person in ("alice", "bob"):
        await store.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                account_id=str(uuid4()), person_id=person, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person}")}),
                state=AccountState.BOUND))
    try:
        yield store
    finally:
        await engine.dispose()


async def test_the_issuer_is_cleared_of_what_was_ended_once_it_answers_and_of_nothing_newer(
    store: SqlBindingStore,
) -> None:
    issuer = _Issuer(down=True)
    cleanup = ClientSignInCleanup(store, issuer)  # type: ignore[arg-type]
    issuer.approve("alice", "old", 0)
    issuer.approve("bob", "bobs", 0)
    await store.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.SUSPENDED)
    await store.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.ACTIVE)
    issuer.approve("alice", "new", 1)

    assert await cleanup.reconcile() == ()
    assert len(await store.incomplete_operations()) == 1
    issuer.down = False
    assert len(await cleanup.reconcile()) == 1
    assert issuer.names("alice") == ["new"] and issuer.names("bob") == ["bobs"]
    assert await store.incomplete_operations() == ()


async def test_a_merged_identitys_client_sign_ins_are_all_cleared(store: SqlBindingStore) -> None:
    issuer = _Issuer()
    issuer.approve("bob", "bobs", 0)
    issuer.approve("alice", "hers", 0)
    await store.consolidate(survivor="alice", former="bob")
    await ClientSignInCleanup(store, issuer).reconcile()  # type: ignore[arg-type]
    assert issuer.names("bob") == [] and issuer.names("alice") == ["hers"]


async def test_the_person_is_told_when_an_ending_commits(
    store: SqlBindingStore, clean_pg_url: str,
) -> None:
    heard: asyncio.Queue[str] = asyncio.Queue()
    connection = await connect_listener(listen_dsn(clean_pg_url), "ending-test")
    try:
        await connection.add_listener(
            CHANGES_CHANNEL, lambda *args: heard.put_nowait(args[-1]))
        await store.revoke_binding(account=Identifier("signal", "uuid", "sig-alice"))
        await store.announce_client_sign_ins("bob")
        told = [decode_change(await asyncio.wait_for(heard.get(), 15)) for _ in range(2)]
    finally:
        await connection.close()
    assert told == [own_change("alice", "client-sign-ins"), own_change("bob", "client-sign-ins")]
