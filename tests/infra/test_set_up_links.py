"""The set-up link in Nora's record: when one is made, what ends it, and that using it up, the
person and what they may do are one change (docs/design/system/connections.md)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from types import MappingProxyType
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.access_contract import (
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.resource_registry import INSTANCE
from nora.domain.set_up import HANDLE, TRIES, Ended, FirstPerson
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import ROW_HISTORY
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_OPERATION, MANAGED_PERSON
from nora.infra.sql.set_up_links import SqlSetUpLinks
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import new_set_up_secret

UNIT = ResourceAddress(ResourceKind.UNIT, "home")


class Record:
    def __init__(self, engine: Any) -> None:
        self.engine, self.links = engine, SqlSetUpLinks(engine)
        self.statements = SqlStatementRecord(engine)

    async def link(self) -> str:
        secret = new_set_up_secret()
        assert await self.links.make(secret) is not None
        return secret

    async def begun(self, secret: str, name: str) -> str:
        ceremony = str(uuid.uuid4())
        assert await self.links.begin(
            secret, ceremony, FirstPerson(f"person_{name}", f"kratos-{name}", name))
        return ceremony

    async def use(self, secret: str, ceremony: str, name: str) -> Ended:
        return await self.links.look_after(
            secret, ceremony, statements=[
                Statement(Identity(f"person_{name}"), action, INSTANCE, Effect.ALLOW, authored())
                for action in MANAGEMENT_ACTIONS],
            operation=OperationRecord(
                f"set-up:{name}", "delegate", OperationJournalState.INCOMPLETE,
                MappingProxyType({"publish": "pending"})))

    async def give(self, action: Action, on: ResourceAddress, *, effect: Effect = Effect.ALLOW,
                   ) -> Statement:
        given = Statement(Identity("somebody"), action, on, effect, authored())
        await self.statements.change(add=[given], operation_id=uuid.uuid4().hex)
        return given

    async def people(self) -> list[str]:
        async with self.engine.connect() as conn:
            return list(await conn.scalars(sa.select(MANAGED_PERSON.c.person_id)))

    async def change_link(self, **changed: Any) -> None:
        async with self.engine.begin() as conn:
            row = sa.select(MANAGED_OPERATION.c.snapshot).where(
                MANAGED_OPERATION.c.operation_id == "set-up-link")
            await conn.execute(sa.update(MANAGED_OPERATION).where(
                MANAGED_OPERATION.c.operation_id == "set-up-link").values(
                    snapshot={**await conn.scalar(row), **changed}))


@pytest.fixture
async def record(clean_pg_url: str) -> AsyncIterator[Record]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield Record(engine)
    finally:
        await engine.dispose()


async def test_a_link_opens_until_another_is_made(record: Record) -> None:
    first = await record.link()
    assert await record.links.opens(first) and await record.links.opens(first)
    second = await record.link()
    assert not await record.links.opens(first)
    assert await record.links.opens(second)


async def test_a_link_that_is_old_opens_nothing(record: Record) -> None:
    secret = await record.link()
    ceremony = await record.begun(secret, "ada")
    await record.change_link(until="2026-01-01T00:00:00+00:00")
    assert not await record.links.opens(secret)
    assert not await record.links.begin(secret, "x", FirstPerson("p", "k", "n"))
    assert await record.use(secret, ceremony, "ada") is Ended.CLOSED
    assert await record.people() == []


@pytest.mark.parametrize("on", [INSTANCE, UNIT])
async def test_no_link_is_made_or_opens_once_somebody_looks_after_her_or_did(
    record: Record, on: ResourceAddress,
) -> None:
    secret = await record.link()
    ceremony = await record.begun(secret, "ada")
    given = await record.give(Action.DELEGATE, on)

    async def _over() -> None:
        assert not await record.links.opens(secret)
        assert await record.links.make(new_set_up_secret()) is None
        assert await record.use(secret, ceremony, "ada") is Ended.ANOTHER_WAS_FIRST

    await _over()
    await record.statements.change(release=[given], operation_id="taken-back")
    assert await record.statements.all_statements() == ()
    await _over()
    assert await record.people() == []


async def test_what_is_less_than_delegating_leaves_the_link_open(record: Record) -> None:
    secret = await record.link()
    await record.give(Action.MANAGE_MEMBERS, UNIT)
    await record.give(Action.DELEGATE, UNIT, effect=Effect.DENY)
    assert await record.links.opens(secret)


async def test_a_guess_takes_no_try_and_one_that_names_the_link_does(record: Record) -> None:
    secret = await record.link()
    for _ in range(TRIES + 1):
        assert not await record.links.opens(new_set_up_secret())
    assert await record.links.opens(secret)
    for _ in range(TRIES):
        assert not await record.links.opens(secret[:HANDLE] + new_set_up_secret()[HANDLE:])
    assert not await record.links.opens(secret)


async def test_a_link_begins_only_so_often_and_what_was_begun_is_still_finished(
    record: Record,
) -> None:
    secret = await record.link()
    ceremonies = [await record.begun(secret, f"n{number}") for number in range(TRIES)]
    assert not await record.links.begin(secret, "more", FirstPerson("p", "k", "n"))
    assert await record.use(secret, ceremonies[-1], f"n{TRIES - 1}") is Ended.YOURS


async def test_of_many_at_once_one_is_registered_and_the_others_changed_nothing(
    record: Record,
) -> None:
    secret = await record.link()
    names = [f"n{number}" for number in range(6)]
    ceremonies = {name: await record.begun(secret, name) for name in names}
    ended = await asyncio.gather(*(
        record.use(secret, ceremonies[name], name) for name in names))
    assert sorted(one.value for one in ended) == ["another_was_first"] * 5 + ["yours"]
    winner = names[ended.index(Ended.YOURS)]
    assert await record.people() == [f"person_{winner}"]
    held = await record.statements.all_statements()
    assert {one.action for one in held} == MANAGEMENT_ACTIONS
    assert {(one.subject, one.resource) for one in held} == {
        (Identity(f"person_{winner}"), INSTANCE)}
    bindings = SqlBindingStore(record.engine)
    assert [one.operation_id for one in await bindings.incomplete_operations()] == [
        f"set-up:{winner}"]
    # Used up: the winner's own request sent again finds a closed link.
    assert await record.use(secret, ceremonies[winner], winner) is Ended.CLOSED
    assert not await record.links.opens(secret)


async def test_a_change_that_breaks_half_way_leaves_the_link_and_nothing_else(
    record: Record,
) -> None:
    secret = await record.link()
    ceremony = await record.begun(secret, "ada")
    async with record.engine.begin() as conn:  # the last write but one is refused
        await conn.execute(sa.text(
            "INSERT INTO managed_operation (operation_id, kind, state) "
            "VALUES ('set-up:ada', 'another', 'complete')"))
    with pytest.raises(Exception, match="different effect"):
        await record.use(secret, ceremony, "ada")
    assert await record.people() == []
    assert await record.statements.all_statements() == ()
    assert await record.links.opens(secret)


async def test_a_ceremony_belongs_to_the_link_it_was_begun_with(record: Record) -> None:
    old = await record.link()
    ceremony = await record.begun(old, "ada")
    new = await record.link()
    assert await record.links.begun(new, ceremony) is Ended.CLOSED
    assert await record.use(new, ceremony, "ada") is Ended.CLOSED
    assert await record.use(old, ceremony, "ada") is Ended.CLOSED


async def test_neither_the_secret_nor_a_ceremony_is_kept_anywhere(record: Record) -> None:
    secret = await record.link()
    ceremony = await record.begun(secret, "ada")
    assert await record.use(secret, ceremony, "ada") is Ended.YOURS
    async with record.engine.connect() as conn:
        kept = [json.dumps([str(value) for value in row]) for table in (
            MANAGED_OPERATION, ROW_HISTORY, ACCESS_STATEMENT)
            for row in await conn.execute(sa.select(table))]
    assert any("set-up-link" in row for row in kept)
    assert not [row for row in kept if secret[HANDLE:] in row or ceremony in row]


async def test_a_link_that_was_used_opens_nothing_whatever_became_of_the_record(
    record: Record,
) -> None:
    secret = await record.link()
    ceremony = await record.begun(secret, "ada")
    assert await record.use(secret, ceremony, "ada") is Ended.YOURS
    async with record.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
        await conn.execute(sa.delete(ACCESS_STATEMENT))
        await conn.execute(sa.delete(ROW_HISTORY))
    assert not await record.links.opens(secret)
    assert await record.use(secret, ceremony, "ada") is Ended.CLOSED
