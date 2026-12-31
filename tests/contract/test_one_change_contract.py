"""Shared contract for `BindingStore.one_change`, over the fakes and over real Postgres: what the
stores of people, access, links and operations write in it stands together or not at all."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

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
)
from nora.domain.managed import (
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.account_links import SqlLinkRequests
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeLinkRequests
from nora.testing.statement_record import FakeStatementRecord
from tests.contract.test_binding_store_contract import ACCOUNT_1, _account
from tests.unit.test_account_linking_state import NONCES, pending

ALICE, ROOM = "person_alice", Scope(ScopeKind.ROOM, "signal/conv-1")
PLACE = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/conv-1")
MAY_SPEAK = Statement(Identity(ALICE), Action.SPEAK, PLACE, Effect.ALLOW, authored())
MAY_VIEW = Statement(Identity(ALICE), Action.VIEW, PLACE, Effect.ALLOW, authored())
WROTE = OperationRecord(
    "op-1", "grant_access", OperationJournalState.COMPLETE, MappingProxyType({}))
ASKED = pending()
NOTHING = (False, frozenset(), False, False)
ALL = (True, frozenset({MAY_SPEAK}), True, True)


@dataclass
class _World:
    bindings: Any
    statements: Any
    links: Any
    #: The same stores as another process has them.
    beside: _World | None = field(default=None)

    async def seen(self) -> tuple[bool, frozenset[Statement], bool, bool]:
        return (bool(await self.bindings.members_of(ROOM)),
                frozenset(await self.statements.all_statements()),
                await self.bindings.operation("op-1") is not None,
                await self.links.get(ASKED.request_id) is not None)

    async def write(self) -> None:
        for done in (
            await self.bindings.record_operation(WROTE),
            await self.statements.change(add=(MAY_SPEAK,), operation_id="op-1"),
            await self.bindings.set_membership(
                person_id=ALICE, scope=ROOM, member=True, source="authored"),
        ):
            assert done.status is OutcomeStatus.COMPLETE, done
        await self.links.create(ASKED, nonces=NONCES)


@pytest.fixture(params=["memory", "sql"])
async def world(request: pytest.FixtureRequest, clean_pg_url: str) -> AsyncIterator[_World]:
    if request.param == "memory":
        made, engines = _World(FakeBindingStore(), FakeStatementRecord(), FakeLinkRequests()), []
    else:
        engines = [create_sql_engine(clean_pg_url), create_sql_engine(clean_pg_url)]
        made, made.beside = (
            _World(SqlBindingStore(one), SqlStatementRecord(one), SqlLinkRequests(one))
            for one in engines)
    await made.bindings.register(
        person=ManagedPerson(ALICE, PersonLifecycle.ACTIVE), account=_account(ACCOUNT_1),
        membership=None)
    try:
        yield made
    finally:
        for engine in engines:
            await engine.dispose()


async def test_the_stores_see_each_others_writes_and_nobody_else_does_before_the_end(
    world: _World,
) -> None:
    async with world.bindings.mutation(), world.bindings.one_change():
        await world.write()
        assert await world.seen() == ALL
        if world.beside is not None:
            assert await asyncio.create_task(world.beside.seen()) == NOTHING
            # Nor a task of its own beside it, which would share the connection.
            assert await asyncio.create_task(world.seen()) == NOTHING
    assert await world.seen() == ALL
    assert world.beside is None or await world.beside.seen() == ALL


async def test_one_that_raises_leaves_nothing_of_any_store(world: _World) -> None:
    with pytest.raises(RuntimeError, match="midway"):
        async with world.bindings.one_change():
            await world.write()
            raise RuntimeError("midway")
    assert await world.seen() == NOTHING
    await world.write()  # and the stores write on their own again
    assert await world.seen() == ALL


async def test_a_write_that_is_refused_leaves_the_rest_of_the_change(world: _World) -> None:
    refused = Statement(ANYONE, Action.DELEGATE, PLACE, Effect.ALLOW, authored())
    async with world.bindings.one_change():
        await world.write()
        done = await world.statements.change(add=(refused,), operation_id="op-1")
        assert done.status is OutcomeStatus.DENIED
        assert (await world.statements.change(
            add=(MAY_VIEW,), operation_id="op-1")).status is OutcomeStatus.COMPLETE
    assert await world.seen() == (True, frozenset({MAY_SPEAK, MAY_VIEW}), True, True)


async def test_one_inside_another_is_undone_alone_and_ends_with_the_outer_one(
    world: _World,
) -> None:
    with pytest.raises(RuntimeError, match="outer"):
        async with world.bindings.one_change():
            with pytest.raises(RuntimeError, match="inner"):
                async with world.bindings.one_change():
                    await world.statements.change(add=(MAY_VIEW,), operation_id="op-1")
                    raise RuntimeError("inner")
            async with world.bindings.one_change():
                await world.write()
            assert await world.seen() == ALL
            raise RuntimeError("outer")
    assert await world.seen() == NOTHING


@pytest.mark.parametrize("world", ["sql"], indirect=True)
async def test_a_store_of_another_engine_is_refused_instead_of_writing_beside_the_change(
    world: _World,
) -> None:
    assert world.beside is not None
    beside = world.beside
    for use in (lambda: beside.statements.change(add=(MAY_VIEW,), operation_id="op-2"),
                lambda: beside.links.get(ASKED.request_id),
                lambda: beside.bindings.members_of(ROOM)):
        with pytest.raises(RuntimeError, match="another engine"):
            async with world.bindings.one_change():
                await world.write()
                async with asyncio.timeout(5):  # beside the change it could wait for it for ever
                    await use()
        assert await world.seen() == NOTHING
