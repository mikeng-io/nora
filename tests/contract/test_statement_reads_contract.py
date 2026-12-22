"""Shared contract for `StatementReads` (`FakeStatementReads` and `SqlStatementReads`): the rows
standing on one resource, each subject as the identity it now is."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
    derived_from,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.managed_ports import BindingStore, StatementReads
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import SqlStatementReads, StatementRecord
from nora.testing.managed import FakeBindingStore
from nora.testing.statement_reads import FakeStatementReads
from nora.testing.statement_record import FakeStatementRecord

UNIT = ResourceAddress(ResourceKind.UNIT, "unit-a")
ROOM = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/conv-1")
OTHER = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/conv-2")
ROSTER = derived_from('sync:["bridge","conv-1"]')


@dataclass
class Stores:
    record: StatementRecord
    bindings: BindingStore
    reads: StatementReads


@pytest.fixture(params=["memory", "sql"])
async def stores(request: Any, clean_pg_url: str) -> AsyncIterator[Stores]:
    if request.param == "memory":
        record, bindings = FakeStatementRecord(), FakeBindingStore()
        yield Stores(record, bindings, FakeStatementReads(record, bindings))
        return
    engine = create_sql_engine(clean_pg_url)
    try:
        yield Stores(SqlStatementRecord(engine), SqlBindingStore(engine), SqlStatementReads(engine))
    finally:
        await engine.dispose()


async def _person(bindings: BindingStore, person_id: str, name: str) -> None:
    out = await bindings.register(
        person=ManagedPerson(person_id, PersonLifecycle.ACTIVE, display_name=name),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person_id, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", str(uuid4()))}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE


def _allow(subject: str, resource: ResourceAddress, source: Any = None) -> Statement:
    return Statement(Identity(subject), Action.VIEW, resource, Effect.ALLOW, source or authored())


async def test_only_the_rows_standing_on_the_asked_resource_are_read(stores: Stores) -> None:
    await _person(stores.bindings, "ada", "Ada")
    held = (
        _allow("ada", ROOM), _allow("ada", ROOM, ROSTER),
        Statement(ANYONE, Action.SPEAK, ROOM, Effect.ALLOW, authored()),
    )
    elsewhere = (_allow("ada", OTHER), _allow("ada", UNIT))
    out = await stores.record.change(add=(*held, *elsewhere), operation_id="op-seed")
    assert out.status is OutcomeStatus.COMPLETE

    rows = await stores.reads.statements_on(ROOM)

    assert {row.statement for row in rows} == set(held)
    assert {(row.holder, row.name) for row in rows} == {(Identity("ada"), "Ada"), (ANYONE, "")}
    assert all(row.since.utcoffset() is not None for row in rows)
    assert await stores.reads.statements_on(ResourceAddress(ResourceKind.SPACE, "x/y")) == ()


async def test_a_merged_subject_is_read_as_the_one_it_became_and_suspension_changes_nothing(
    stores: Stores,
) -> None:
    for person, name in (("ada", "Ada"), ("ada-before", "Ada too"), ("cy", "Cy")):
        await _person(stores.bindings, person, name)
    out = await stores.record.change(
        add=(_allow("ada-before", ROOM), _allow("cy", ROOM), _allow("nobody-known", ROOM)),
        operation_id="op-seed",
    )
    assert out.status is OutcomeStatus.COMPLETE
    merged = await stores.bindings.consolidate(survivor="ada", former="ada-before")
    assert merged.status is OutcomeStatus.COMPLETE
    await stores.bindings.set_lifecycle(person_id="cy", lifecycle=PersonLifecycle.SUSPENDED)

    rows = {row.statement.subject: row for row in await stores.reads.statements_on(ROOM)}

    assert (rows[Identity("ada-before")].holder, rows[Identity("ada-before")].name) == (
        Identity("ada"), "Ada")
    assert (rows[Identity("cy")].holder, rows[Identity("cy")].name) == (Identity("cy"), "Cy")
    unknown = rows[Identity("nobody-known")]
    assert (unknown.holder, unknown.name) == (Identity("nobody-known"), "")
