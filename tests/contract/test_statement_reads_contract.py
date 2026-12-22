"""Shared contract for `StatementReads` (`FakeStatementReads` and `SqlStatementReads`): the rows
standing on one resource, each subject as the identity it now is, and the pages of subjects
across many, in one order."""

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
from nora.domain.managed_ports import BindingStore, StatementReads, SubjectsAsked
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


SPACE = ResourceAddress(ResourceKind.SPACE, "signal/space-1")
EVERY = frozenset(Action)


async def _subjects(stores: Stores, asked: SubjectsAsked, limit: int = 50) -> list[Any]:
    """Every page of `asked` walked with `limit`, each holder with their name and count."""
    found: list[Any] = []
    after = None
    while True:
        page = await stores.reads.subjects_within(asked, after=after, limit=limit)
        assert page is not None
        found += [(item.holder, item.name, item.statements) for item in page]
        if len(page) < limit:
            return found
        after = page[-1].holder


async def test_subjects_come_in_one_total_order_case_ignored_nameless_last(
    stores: Stores,
) -> None:
    for person, name in (("p-b", "bea"), ("p-a2", "Ann"), ("p-a1", "ann"), ("p-z", "Zed"),
                         ("p-same2", "Mo"), ("p-same1", "Mo"), ("p-blank", ""),
                         ("p-wang", "王小明"), ("p-li", "李四"), ("p-emile", "Émile"),
                         ("p-anna", "ánna")):
        await _person(stores.bindings, person, name)
    people = ("p-b", "p-a2", "p-a1", "p-z", "p-same2", "p-same1", "p-blank", "p-unknown",
              "p-wang", "p-li", "p-emile", "p-anna")
    out = await stores.record.change(add=(
        *(_allow(p, ROOM) for p in people),
        _allow("p-z", UNIT), _allow("p-z", ROOM, ROSTER),
        Statement(ANYONE, Action.SPEAK, ROOM, Effect.ALLOW, authored()),
    ), operation_id="op-seed")
    assert out.status is OutcomeStatus.COMPLETE
    asked = SubjectsAsked(places={ROOM: EVERY, UNIT: EVERY})
    expected = [
        (ANYONE, "", 1), (Identity("p-a1"), "ann", 1), (Identity("p-a2"), "Ann", 1),
        (Identity("p-b"), "bea", 1), (Identity("p-same1"), "Mo", 1),
        (Identity("p-same2"), "Mo", 1), (Identity("p-z"), "Zed", 2),
        (Identity("p-anna"), "ánna", 1), (Identity("p-emile"), "Émile", 1),
        (Identity("p-li"), "李四", 1), (Identity("p-wang"), "王小明", 1),
        (Identity("p-blank"), "", 1), (Identity("p-unknown"), "", 1),
    ]

    assert await _subjects(stores, asked) == expected
    assert await _subjects(stores, asked, limit=1) == expected
    assert await _subjects(stores, asked, limit=2) == expected


async def test_subjects_read_only_the_places_and_actions_asked(stores: Stores) -> None:
    for person, name in (("ada", "Ada"), ("ada-before", "Ada too"), ("cy", "Cy")):
        await _person(stores.bindings, person, name)
    out = await stores.record.change(add=(
        _allow("ada", ROOM), _allow("ada-before", ROOM), _allow("ada-before", OTHER),
        Statement(Identity("cy"), Action.SPEAK, ROOM, Effect.DENY, authored()),
        _allow("cy", SPACE),
    ), operation_id="op-seed")
    assert out.status is OutcomeStatus.COMPLETE
    assert (await stores.bindings.consolidate(survivor="ada", former="ada-before")).status \
        is OutcomeStatus.COMPLETE
    asked = SubjectsAsked(places={ROOM: frozenset({Action.VIEW}), SPACE: EVERY})

    assert await _subjects(stores, asked) == [
        (Identity("ada"), "Ada", 1), (Identity("cy"), "Cy", 1)]
    rows = await stores.reads.statements_of(asked, (Identity("ada"),))
    assert {(row.statement.subject, row.statement.resource, row.holder) for row in rows} == {
        (Identity("ada"), ROOM, Identity("ada")), (Identity("ada-before"), ROOM, Identity("ada"))}
    assert await stores.reads.statements_of(asked, ()) == ()


async def test_subjects_filter_by_person_and_by_part_of_a_name_taken_literally(
    stores: Stores,
) -> None:
    for person, name in (("p1", "50%_off"), ("p2", "50xyoff"), ("p3", "Half_Moon"),
                         ("p4", "halfmoon")):
        await _person(stores.bindings, person, name)
    out = await stores.record.change(add=(
        *(_allow(p, ROOM) for p in ("p1", "p2", "p3", "p4")),
        Statement(ANYONE, Action.VIEW, ROOM, Effect.ALLOW, authored()),
    ), operation_id="op-seed")
    assert out.status is OutcomeStatus.COMPLETE

    async def holders(**filters: Any) -> list[Any]:
        found = await _subjects(stores, SubjectsAsked(places={ROOM: EVERY}, **filters))
        return [holder for holder, _, _ in found]

    assert await holders(text="%_") == [Identity("p1")]
    assert await holders(text="F_m") == [Identity("p3")]
    assert await holders(text="50") == [Identity("p1"), Identity("p2")]
    assert await holders(person=Identity("p4")) == [Identity("p4")]
    assert await holders(person=ANYONE) == [ANYONE]
    assert await holders(person=Identity("p4"), text="50") == []
    rows = await stores.reads.statements_of(
        SubjectsAsked(places={ROOM: EVERY}, text="moon"), (Identity("p3"), Identity("p1")))
    assert {row.holder for row in rows} == {Identity("p3")}


async def test_a_place_is_read_only_from_the_holders_the_same_question_finds(
    stores: Stores,
) -> None:
    for person, name in (("ada", "Ada"), ("bo", "Bo"), ("cy", "Cy"), ("elsewhere", "Eve"),
                         ("nameless", "")):
        await _person(stores.bindings, person, name)
    lost = _allow("cy", ROOM)
    out = await stores.record.change(
        add=(_allow("ada", ROOM), _allow("bo", ROOM), lost, _allow("elsewhere", OTHER)),
        operation_id="op-seed")
    assert out.status is OutcomeStatus.COMPLETE
    asked = SubjectsAsked(places={ROOM: EVERY})
    after_ada = await stores.reads.subjects_within(asked, after=Identity("ada"), limit=5)
    assert after_ada is not None and [i.holder for i in after_ada] == [
        Identity("bo"), Identity("cy")]
    out = await stores.record.change(release=(lost,), operation_id="op-lose")
    assert out.status is OutcomeStatus.COMPLETE

    for gone in ("cy", "elsewhere", "nameless", "nobody-known"):
        assert await stores.reads.subjects_within(
            asked, after=Identity(gone), limit=5) is None, gone
    assert await stores.reads.subjects_within(asked, after=ANYONE, limit=5) is None
    only_bo = SubjectsAsked(places={ROOM: EVERY}, person=Identity("bo"))
    assert await stores.reads.subjects_within(only_bo, after=Identity("ada"), limit=5) is None
