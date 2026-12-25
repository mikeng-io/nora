"""Shared contract for `StatementReads` (`FakeStatementReads` and `SqlStatementReads`): the rows
standing on one resource, each subject as the identity it now is, and the pages of subjects
across many, in one order."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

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
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.managed_ports import (
    BindingStore,
    PeopleAsked,
    StatementChange,
    StatementReads,
    SubjectsAsked,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema_managed import ACCESS_STATEMENT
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
    # People come in the same order, a member who holds nothing among them, and nobody unknown.
    await _person(stores.bindings, "p-member", "Carl")
    await stores.bindings.set_membership(
        person_id="p-member", scope=HERE, member=True, source="registration")
    within = PeopleAsked(frozenset({HERE}), {ROOM: EVERY, UNIT: EVERY})
    people_there = await stores.reads.people_within(within, after=None, limit=50)
    assert people_there is not None
    ids = [holder.id for holder, _, _ in expected
           if isinstance(holder, Identity) and holder.id != "p-unknown"]
    assert [p.person_id for p in people_there] == [*ids[:3], "p-member", *ids[3:]]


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


HERE, THERE = Scope(ScopeKind.ROOM, "signal/conv-1"), Scope(ScopeKind.ROOM, "signal/conv-2")


async def test_people_are_the_members_and_the_holders_asked_for_and_nobody_else(
    stores: Stores,
) -> None:
    for person, name in (("ada", "Ada"), ("ada-before", "Ada too"), ("bo", "bo"), ("cy", "Cy"),
                         ("left", "Left"), ("away", "Away"), ("speaks", "Speaks"),
                         ("nameless", "")):
        await _person(stores.bindings, person, name)
    for person, scope, member in (
        ("bo", HERE, True), ("bo", THERE, True), ("nameless", HERE, True), ("left", HERE, True),
        ("left", HERE, False), ("away", THERE, True), ("cy", HERE, True),
    ):
        await stores.bindings.set_membership(
            person_id=person, scope=scope, member=member, source="registration")
    await stores.bindings.set_membership(
        person_id="bo", scope=HERE, member=True, source='sync:["bridge","conv-1"]')
    await stores.bindings.set_lifecycle(person_id="cy", lifecycle=PersonLifecycle.SUSPENDED)
    out = await stores.record.change(add=(
        _allow("ada-before", ROOM), _allow("nobody-known", ROOM), _allow("away", OTHER),
        Statement(Identity("speaks"), Action.SPEAK, ROOM, Effect.ALLOW, authored()),
        Statement(ANYONE, Action.VIEW, ROOM, Effect.ALLOW, authored()),
    ), operation_id="op-seed")
    assert out.status is OutcomeStatus.COMPLETE
    await stores.bindings.consolidate(survivor="ada", former="ada-before")
    asked = PeopleAsked(frozenset({HERE}), {ROOM: frozenset({Action.VIEW})})

    found = await stores.reads.people_within(asked, after=None, limit=50)

    assert found is not None
    assert [(p.person_id, p.name, p.suspended) for p in found] == [
        ("ada", "Ada", False), ("bo", "bo", False), ("cy", "Cy", True), ("nameless", "", False)]
    assert dict(found[1].seen) == {
        HERE: frozenset({"registration", 'sync:["bridge","conv-1"]'})}
    assert found[0].seen == () and len(found[0].accounts) == 2
    walked, after = [], None
    while page := await stores.reads.people_within(asked, after=after, limit=1):
        walked += page
        after = page[-1].person_id
    assert [p.person_id for p in walked] == [p.person_id for p in found]
    for gone in ("away", "left", "speaks", "nobody-known", "ada-before"):
        assert await stores.reads.people_within(asked, after=gone, limit=5) is None, gone
    nobody = PeopleAsked(frozenset(), {})
    assert await stores.reads.people_within(nobody, after=None, limit=5) == ()


async def test_people_are_searched_by_a_part_of_their_name_taken_literally(
    stores: Stores,
) -> None:
    for person, name in (("p1", "50%_off"), ("p2", "50xyoff"), ("p3", "Half_Moon")):
        await _person(stores.bindings, person, name)
        await stores.bindings.set_membership(
            person_id=person, scope=HERE, member=True, source="registration")

    async def named(text: str) -> list[str]:
        found = await stores.reads.people_within(
            PeopleAsked(frozenset({HERE}), {}, text=text), after=None, limit=5)
        assert found is not None
        return [person.person_id for person in found]

    assert await named("%_") == ["p1"]
    assert await named("F_m") == ["p3"]
    assert await named("50") == ["p1", "p2"]


async def test_a_persons_bound_accounts_come_whole_and_a_revoked_one_never(
    stores: Stores,
) -> None:
    ids = {name: Identifier("signal", kind, value) for name, kind, value in (
        ("phone", "phone", "+15550100001"), ("uuid", "uuid", str(uuid4())),
        ("gone", "uuid", str(uuid4())))}
    person = ManagedPerson("ada", PersonLifecycle.ACTIVE, display_name="Ada")
    for held, label in (({ids["phone"], ids["uuid"]}, "home"), ({ids["gone"]}, None)):
        await stores.bindings.register(person=person, account=ManagedAccount(
            account_id=str(uuid4()), person_id="ada", platform="signal",
            identifiers=frozenset(held), state=AccountState.BOUND, label=label))
    await stores.bindings.revoke_binding(account=ids["gone"])
    await stores.bindings.set_membership(
        person_id="ada", scope=HERE, member=True, source="registration")

    found = await stores.reads.people_within(
        PeopleAsked(frozenset({HERE}), {}), after=None, limit=5)

    assert found is not None
    assert [(a.platform, a.label, a.identifiers) for a in found[0].accounts] == [
        ("signal", "home", frozenset({ids["phone"], ids["uuid"]}))]


VIEWS_HERE = SubjectsAsked(places={ROOM: frozenset({Action.VIEW})})


async def _changes(
    stores: Stores, limit: int = 50, asked: SubjectsAsked = VIEWS_HERE,
) -> list[StatementChange]:
    """Every change `asked` names, a page at a time, as the route's cursor walks them."""
    found: list[StatementChange] = []
    while True:
        before = found[-1].at if found else None
        page = await stores.reads.changes_of(
            asked, before=before, skip=sum(change.at == before for change in found), limit=limit)
        found += page
        if len(page) < limit:
            return found


def _told(changes: list[StatementChange]) -> list[tuple[str, bool, bool]]:
    return [(c.holder.id if isinstance(c.holder, Identity) else "anyone",
             c.statement.source == authored(), c.given) for c in changes]


async def test_changes_on_a_resource_come_newest_first_each_source_for_itself(
    stores: Stores,
) -> None:
    await _person(stores.bindings, "ada", "Ada")
    speak = Statement(Identity("ada"), Action.SPEAK, ROOM, Effect.ALLOW, authored())
    anyone = Statement(ANYONE, Action.VIEW, ROOM, Effect.ALLOW, authored())
    given = _allow("ada", ROOM)
    for n, (add, release) in enumerate((
        ((given, speak, _allow("ada", OTHER), _allow("ada", UNIT)), ()),
        ((_allow("ada", ROOM, ROSTER),), ()), ((), (given,)), ((given, anyone), ()),
        ((given,), ()),
    )):
        out = await stores.record.change(add=add, release=release, operation_id=f"op-{n}")
        assert out.status is OutcomeStatus.COMPLETE

    changes = await _changes(stores)

    assert _told(changes) == [
        ("anyone", True, True), ("ada", True, True), ("ada", True, False), ("ada", False, True),
        ("ada", True, True)]
    assert [c.name for c in changes] == ["", "Ada", "Ada", "Ada", "Ada"]
    assert {c.statement.resource for c in changes} == {ROOM}
    assert all(c.at.utcoffset() is not None and c.by is None for c in changes)
    assert [c.at for c in changes] == sorted((c.at for c in changes), reverse=True)
    assert await _changes(stores, limit=1) == changes == await _changes(stores, limit=2)


async def test_changes_on_several_resources_name_each_and_keep_to_the_person_asked_for(
    stores: Stores,
) -> None:
    for person, name in (("ada", "Ada"), ("ada-before", "Ada too"), ("bo", "Bo")):
        await _person(stores.bindings, person, name)
    deny = Statement(Identity("ada"), Action.SPEAK, UNIT, Effect.DENY, authored())
    anyone = Statement(ANYONE, Action.VIEW, ROOM, Effect.ALLOW, authored())
    for n, add in enumerate((
        _allow("ada-before", ROOM), _allow("ada", OTHER), _allow("ada", UNIT), deny,
        _allow("bo", ROOM), anyone,
    )):
        await stores.record.change(add=(add,), operation_id=f"op-{n}")
    await stores.bindings.consolidate(survivor="ada", former="ada-before")
    places = {ROOM: EVERY, UNIT: frozenset({Action.SPEAK})}

    async def told(person: Any = None) -> list[Any]:
        found = await _changes(stores, asked=SubjectsAsked(places=places, person=person))
        return [(c.holder, c.statement.resource, c.statement.action) for c in found]

    ada = [(Identity("ada"), UNIT, Action.SPEAK), (Identity("ada"), ROOM, Action.VIEW)]
    others = [(ANYONE, ROOM, Action.VIEW), (Identity("bo"), ROOM, Action.VIEW)]
    assert await told() == others + ada
    assert await told(Identity("ada")) == ada
    assert await told(ANYONE) == others[:1]
    assert await told(Identity("ada-before")) == []


async def test_identities_that_became_one_change_nothing_and_read_as_one_always(
    stores: Stores,
) -> None:
    for person, name in (("ada", "Ada"), ("ada-before", "Ada too")):
        await _person(stores.bindings, person, name)
    before, now = _allow("ada-before", ROOM), _allow("ada", ROOM)
    await stores.record.change(add=(before,), operation_id="op-1")
    first = await _changes(stores)
    await stores.bindings.consolidate(survivor="ada", former="ada-before")
    # A link moves the statements to the survivor in one change, as `_consolidate` does.
    await stores.record.change(add=(now,), release=(before,), operation_id="op-link")

    linked = await _changes(stores)

    assert _told(linked) == [("ada", True, True)]
    assert linked[0].at == first[0].at and linked[0].name == "Ada"
    await stores.record.change(release=(now,), operation_id="op-3")
    assert _told(await _changes(stores)) == [("ada", True, False), ("ada", True, True)]


async def _asked_by(bindings: BindingStore, operation_id: str, actor: str | None) -> None:
    out = await bindings.record_operation(OperationRecord(
        operation_id, "revoke_access", OperationJournalState.COMPLETE, MappingProxyType({}),
        actor=actor))
    assert out.status is OutcomeStatus.COMPLETE


async def test_each_change_names_who_made_it_and_the_operation_it_was_part_of(
    stores: Stores,
) -> None:
    for person in ("ada", "bo", "bo-before", "cy"):
        await _person(stores.bindings, person, person.title())
    for operation, actor in (
            ("op-give", "ada"), ("op-back", "bo-before"), ("op-list", None), ("op-again", "cy")):
        await _asked_by(stores.bindings, operation, actor)
    held = [_allow("cy", ROOM), _allow("cy", ROOM, ROSTER),
            _allow("cy", ROOM, derived_from('sync:["bridge","conv-2"]'))]
    await stores.record.change(add=held, operation_id="op-give")
    await stores.record.change(release=held, operation_id="op-back")
    await stores.record.change(add=held[:1], operation_id="op-list")
    await stores.record.change(release=held[:1], operation_id="op-again")
    await stores.bindings.consolidate(survivor="bo", former="bo-before")

    changes = await _changes(stores)

    told = [(c.given, c.by and c.by.id, c.by_name, c.operation_id) for c in changes]
    assert told == [
        (False, "cy", "Cy", "op-again"), (True, None, "", "op-list"),
        *[(False, "bo", "Bo", "op-back")] * 3, *[(True, "ada", "Ada", "op-give")] * 3]
    assert await _changes(stores, limit=1) == changes


async def test_who_took_back_what_was_moved_by_a_link_is_named_and_the_link_never_is(
    stores: Stores,
) -> None:
    for person in ("ada", "ada-before", "bo", "cy"):
        await _person(stores.bindings, person, person.title())
    for operation, actor in (("op-give", "bo"), ("op-link", "ada"), ("op-back", "cy")):
        await _asked_by(stores.bindings, operation, actor)
    before, now = _allow("ada-before", ROOM), _allow("ada", ROOM)
    await stores.record.change(add=(before,), operation_id="op-give")
    await stores.bindings.consolidate(survivor="ada", former="ada-before")
    await stores.record.change(add=(now,), release=(before,), operation_id="op-link")
    await stores.record.change(release=(now,), operation_id="op-back")
    assert [(c.given, c.by and c.by.id) for c in await _changes(stores)] == [
        (False, "cy"), (True, "bo")]


async def test_what_was_taken_back_before_that_was_recorded_names_nobody(
    clean_pg_url: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    try:
        stores = Stores(
            SqlStatementRecord(engine), SqlBindingStore(engine), SqlStatementReads(engine))
        await _person(stores.bindings, "ada", "Ada")
        await _asked_by(stores.bindings, "op-give", "ada")
        await stores.record.change(add=(_allow("ada", ROOM),), operation_id="op-give")
        async with engine.begin() as conn:  # as a release was written until then
            await conn.execute(sa.delete(ACCESS_STATEMENT))
        assert [(c.given, c.by and c.by.id, c.operation_id) for c in await _changes(stores)] == [
            (False, None, None), (True, "ada", "op-give")]
    finally:
        await engine.dispose()
