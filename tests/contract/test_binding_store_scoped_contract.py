"""The `BindingStore` contract for nicknames, run against every implementation.

A nickname lives under one canonical person and one exact scope, and the newest asked for there
counts. Nobody absent or suspended gets one, and a link keeps the survivor's where both have one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from types import MappingProxyType
from typing import Any, Protocol
from uuid import uuid4

import pytest

from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedError,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.testing.managed import FakeBindingStore

ACCOUNT_1 = str(uuid4())
ACCOUNT_2 = str(uuid4())
ROOM = Scope(ScopeKind.ROOM, "signal/conv-1")
PERSON = "person_alice"
ACCT = Identifier(platform="signal", kind="uuid", value="85290000101")
ACCT_2 = Identifier(platform="signal", kind="uuid", value="85290000102")


class _Store(Protocol):
    """The surface both implementations offer — the suite type-checks the
    fake and the SQL store against the same contract."""

    def mutation(self) -> AbstractAsyncContextManager[None]: ...
    async def register(self, **kw: Any) -> Any: ...
    async def person(self, person_id: str) -> Any: ...
    async def set_lifecycle(self, **kw: Any) -> Any: ...
    async def consolidate(self, *, survivor: str, former: str) -> Any: ...
    async def record_operation(self, record: OperationRecord) -> Any: ...
    async def operation(self, operation_id: str) -> Any: ...
    async def update_operation(self, record: OperationRecord) -> Any: ...
    async def latest_profile_operation(
        self, person_id: str, *, scope: Scope | None = None
    ) -> Any: ...
    async def set_scoped_name(self, **kw: Any) -> Any: ...
    async def scoped_name_for(self, *, person_id: str, scope: Scope) -> Any: ...
    async def aclose(self) -> None: ...


@pytest.fixture(params=["memory", "sql"])
async def store(request: Any, clean_pg_url: str) -> AsyncIterator[_Store]:
    if request.param == "memory":
        yield FakeBindingStore()
        return
    engine = create_sql_engine(clean_pg_url)
    try:
        yield SqlBindingStore(engine)
    finally:
        await engine.dispose()


def _person(person_id: str = PERSON) -> ManagedPerson:
    return ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE)


def _account(
    account_id: str | None = None,
    person_id: str = PERSON,
    identifiers: frozenset[Identifier] = frozenset({ACCT}),
) -> ManagedAccount:
    return ManagedAccount(
        account_id=account_id or str(uuid4()),
        person_id=person_id,
        platform="signal",
        identifiers=identifiers,
        state=AccountState.BOUND,
    )


def _profile_record(
    op_id: str, *, person: str = PERSON, kind: str = "update_profile",
) -> OperationRecord:
    snapshot = {"target_person": person, "nickname": "Generated local",
                "profile_scope": {"kind": ROOM.kind.value, "id": ROOM.id}}
    return OperationRecord(
        operation_id=op_id, kind=kind,
        state=OperationJournalState.PENDING,
        steps=MappingProxyType({"profile": "pending"}),
        snapshot=MappingProxyType(snapshot))


async def _journal(store: _Store, op_id: str) -> None:
    """Journal the op first — the row's `operation_id` is RESTRICT provenance."""
    await store.record_operation(OperationRecord(
        operation_id=op_id, kind="update_profile",
        state=OperationJournalState.COMPLETE,
        steps=MappingProxyType({}), snapshot=MappingProxyType({})))


async def test_the_newest_nickname_asked_for_in_one_scope_is_the_one_that_counts(store: _Store):
    """Another person's, another kind's and another scope's never supersede it, and one that is
    finished still does."""
    assert await store.latest_profile_operation(PERSON, scope=ROOM) is None
    await store.record_operation(_profile_record("generated-1"))
    await store.record_operation(_profile_record("generated-2", person="person_other"))
    await store.record_operation(_profile_record("generated-3", kind="publish_link"))
    latest = await store.latest_profile_operation(PERSON, scope=ROOM)
    assert latest is not None and latest.operation_id == "generated-1"
    newer = _profile_record("generated-4")
    await store.record_operation(newer)
    await store.update_operation(replace(newer, state=OperationJournalState.COMPLETE))
    latest = await store.latest_profile_operation(PERSON, scope=ROOM)
    assert latest is not None and latest.operation_id == "generated-4"
    for other in (Scope(ScopeKind.UNIT, ROOM.id), Scope(ScopeKind.ROOM, "generated-other")):
        assert await store.latest_profile_operation(PERSON, scope=other) is None


async def test_scoped_name_reads_the_exact_scope_and_nothing_else(store: _Store):
    """A nickname lives under (canonical person, exact scope): the room
    sees its own override, a sibling room and the unit see absence —
    never another scope's name."""
    await store.register(
        person=_person(), account=_account(ACCOUNT_1), membership=None)
    unit = Scope(ScopeKind.UNIT, "generated-unit")
    sibling = Scope(ScopeKind.ROOM, "signal/conv-2")
    assert await store.scoped_name_for(person_id=PERSON, scope=ROOM) is None
    await _journal(store, "generated-op-1")
    outcome = await store.set_scoped_name(
        person_id=PERSON, scope=ROOM, nickname="Generated room name",
        operation_id="generated-op-1")
    assert outcome.status is OutcomeStatus.COMPLETE
    assert (await store.scoped_name_for(person_id=PERSON, scope=ROOM)
            == "Generated room name")
    assert await store.scoped_name_for(person_id=PERSON, scope=sibling) is None
    assert await store.scoped_name_for(person_id=PERSON, scope=unit) is None
    # The newest committed write wins — idempotent same-value replay.
    await _journal(store, "generated-op-2")
    assert (await store.set_scoped_name(
        person_id=PERSON, scope=ROOM, nickname="Generated newer",
        operation_id="generated-op-2")).status is OutcomeStatus.COMPLETE
    assert (await store.set_scoped_name(
        person_id=PERSON, scope=ROOM, nickname="Generated newer",
        operation_id="generated-op-2")).status is OutcomeStatus.COMPLETE
    assert (await store.scoped_name_for(person_id=PERSON, scope=ROOM)
            == "Generated newer")


async def test_scoped_name_refuses_absent_and_suspended_persons(store: _Store):
    await _journal(store, "generated-op-1")
    outcome = await store.set_scoped_name(
        person_id="generated-absent", scope=ROOM, nickname="Generated",
        operation_id="generated-op-1")
    assert outcome.status is OutcomeStatus.DENIED
    await store.register(
        person=_person(), account=_account(ACCOUNT_1), membership=None)
    await store.set_lifecycle(
        person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
    await _journal(store, "generated-op-2")
    outcome = await store.set_scoped_name(
        person_id=PERSON, scope=ROOM, nickname="Generated",
        operation_id="generated-op-2")
    assert outcome.status is OutcomeStatus.DENIED


async def test_scoped_names_fold_through_consolidation(store: _Store):
    """A retired person id reads the survivor's nickname row through the
    alias — never another person's stale label at the same scope."""
    await store.register(
        person=_person(), account=_account(ACCOUNT_1), membership=None)
    await store.register(
        person=_person("person_former"),
        account=_account(ACCOUNT_2, person_id="person_former",
                         identifiers=frozenset({ACCT_2})),
        membership=None)
    await _journal(store, "generated-op-1")
    await store.set_scoped_name(
        person_id="person_former", scope=ROOM, nickname="Generated former",
        operation_id="generated-op-1")
    await _journal(store, "generated-op-2")
    await store.set_scoped_name(
        person_id=PERSON, scope=ROOM, nickname="Generated survivor",
        operation_id="generated-op-2")
    outcome = await store.consolidate(survivor=PERSON, former="person_former")
    assert outcome.status is OutcomeStatus.COMPLETE
    # Collision at the same scope: the survivor's own name wins.
    assert (await store.scoped_name_for(person_id="person_former", scope=ROOM)
            == "Generated survivor")
    # A scope only the former held moves to the survivor.
    unit = Scope(ScopeKind.UNIT, "generated-unit")
    await store.register(
        person=_person("person_late"),
        account=_account(str(uuid4()), person_id="person_late",
                         identifiers=frozenset({
                             Identifier("signal", "uuid", "85290000103")})),
        membership=None)
    await _journal(store, "generated-op-3")
    await store.set_scoped_name(
        person_id="person_late", scope=unit, nickname="Generated unit name",
        operation_id="generated-op-3")
    assert (await store.consolidate(
        survivor=PERSON, former="person_late")).status is OutcomeStatus.COMPLETE
    assert (await store.scoped_name_for(person_id="person_late", scope=unit)
            == "Generated unit name")


async def test_a_blank_scoped_name_is_an_invalid_write(store):
    await store.register(person=_person(), account=_account())
    await _journal(store, "generated-blank-write")
    caught = False
    try:
        await store.set_scoped_name(person_id=PERSON, scope=ROOM,
            nickname="   ", operation_id="generated-blank-write")
    except ManagedError:
        caught = True
    assert caught, "a blank nickname must be rejected"
    assert await store.scoped_name_for(person_id=PERSON, scope=ROOM) is None
    result = await store.set_scoped_name(person_id=PERSON, scope=ROOM,
        nickname="Generated Valid", operation_id="generated-blank-write")
    assert result.status is OutcomeStatus.COMPLETE
    assert await store.scoped_name_for(person_id=PERSON, scope=ROOM) == "Generated Valid"
