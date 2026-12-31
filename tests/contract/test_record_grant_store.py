"""`RecordGrantStore` over real Postgres: the conformance set that the fake and Keto pass, and what
only a store that reads the record itself can promise."""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator, Callable, Iterable

import pytest
import sqlalchemy as sa
from asyncpg import InterfaceError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Identity,
    Question,
    RegisteredResource,
    Statement,
    derived_from,
    expand,
    refusal,
)
from nora.domain.managed import OutcomeStatus, Verdict
from nora.domain.resource_registry import INSTANCE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_ALIAS, MANAGED_PERSON
from nora.infra.sql.statement_record import SqlStatementRecord, statement_values
from nora.people import Everybody, GrantStore, RecordGrantStore, everybody_on_record
from nora.testing.access_conformance import (
    ID_A,
    ID_B,
    ID_C,
    NOWHERE,
    R2,
    REFUSAL_CASES,
    S2,
    TREE,
    U2,
    VERDICT_CASES,
    R,
    RegistryDescription,
    S,
    U,
    allow,
    ask,
    deny,
    direct_room,
)

NOBODY_AT_HOME = "postgresql+asyncpg://nora:nora@127.0.0.1:1/nora"


@pytest.fixture
async def engine(pg_url: str) -> AsyncIterator[AsyncEngine]:
    made = create_sql_engine(pg_url)
    async with made.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON), [
            {"person_id": one.id} for one in (ID_A, ID_B, ID_C)])
    try:
        yield made
    finally:
        await made.dispose()


async def _record(engine: AsyncEngine, statements: Iterable[Statement]) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.delete(ACCESS_STATEMENT))
        for statement in statements:
            await conn.execute(sa.insert(ACCESS_STATEMENT).values(
                **statement_values(statement), operation_id="test"))


async def _suspend(engine: AsyncEngine, person: Identity, lifecycle: str = "suspended") -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.update(MANAGED_PERSON).values(lifecycle=lifecycle).where(
            MANAGED_PERSON.c.person_id == person.id))


async def test_every_verdict_case_is_answered_from_the_record_as_the_contract_says(engine) -> None:
    store: GrantStore = RecordGrantStore(engine)
    wrong = []
    for case in VERDICT_CASES:
        await _record(engine, expand(case.listings, case.registry).statements
                      | set(case.statements))
        answer, = await store.ask([case.question], case.registry)
        if answer.verdict.value != case.expected.value:
            wrong.append((case.group.name, case.name, answer))
    assert not wrong


async def test_a_statement_the_contract_refuses_changes_no_answer_even_if_it_is_there(
    engine,
) -> None:
    """Nothing is left out before a question is asked, as a publish leaves such ones out."""
    store = RecordGrantStore(engine)
    baseline = (allow(ID_A, Action.SPEAK, R), allow(ID_B, Action.DIRECT, U))
    # Well formed until another unit became the primary one, which the table cannot know.
    elsewhere = (allow(ID_A, Action.DIRECT, U2), deny(ID_B, Action.DIRECT, U2))
    questions = [Question(sender, False, action, one.address) for sender, action, one in
                 itertools.product((None, ID_A, ID_B), Action, TREE.registered())]
    await _record(engine, baseline)
    before = await store.ask(questions, TREE)
    there = []
    for statement in (*(case.statement for case in REFUSAL_CASES), *elsewhere):
        assert refusal(statement, TREE) is not None
        try:
            await _record(engine, {*baseline, statement})
        except IntegrityError:
            continue  # the table refuses it itself
        there.append(statement)
        assert await store.ask(questions, TREE) == before, statement
    assert {statement.resource for statement in there} == {NOWHERE, U2}


async def test_who_is_suspended_is_read_with_the_statements_and_not_taken_from_the_caller(
    engine,
) -> None:
    store = RecordGrantStore(engine)
    await _record(engine, [
        allow(ANYONE, Action.VIEW, U), allow(ID_A, Action.DIRECT, U), allow(ID_B, Action.VIEW, U)])
    asked = [ask(ID_A, Action.VIEW, R), ask(ID_A, Action.VIEW, direct_room(ID_A)),
             ask(ID_B, Action.VIEW, R), ask(None, Action.VIEW, R)]
    assert all(answer.allowed for answer in await store.ask(asked, TREE))
    await _suspend(engine, ID_A)
    assert [a.verdict for a in await store.ask(asked, TREE)] == [
        Verdict.DENIED, Verdict.DENIED, Verdict.ALLOWED, Verdict.ALLOWED]
    assert await everybody_on_record(engine) == Everybody(
        {ID_A.id: True, ID_B.id: False, ID_C.id: False})
    await _suspend(engine, ID_A, "active")
    assert all(answer.allowed for answer in await store.ask(asked, TREE))


async def test_a_change_is_in_force_with_its_commit_for_a_store_of_another_process(
    engine, pg_url,
) -> None:
    other = create_sql_engine(pg_url)
    try:
        store, record = RecordGrantStore(other), SqlStatementRecord(engine)
        question = ask(ID_A, Action.SPEAK, R)
        listed = Statement(ID_A, Action.SPEAK, S, allow(ID_A, Action.SPEAK, S).effect,
                           derived_from("roster:a"))
        for add, release, expected in (
                ([listed, allow(ID_A, Action.SPEAK, S)], [], Verdict.ALLOWED),
                ([], [listed], Verdict.ALLOWED),  # another source still holds it
                ([deny(ID_A, Action.SPEAK, INSTANCE)], [], Verdict.DENIED),
                ([], [deny(ID_A, Action.SPEAK, INSTANCE)], Verdict.ALLOWED),
                ([], [allow(ID_A, Action.SPEAK, S)], Verdict.DENIED)):
            done = await record.change(add=add, release=release, operation_id="one")
            assert done.status is OutcomeStatus.COMPLETE
            answer, = await store.ask([question], TREE)
            assert answer.verdict is expected
    finally:
        await other.dispose()


async def test_many_questions_are_one_statement_and_each_gets_its_own_answer(engine) -> None:
    await _record(engine, [
        allow(ID_A, Action.SPEAK, U), deny(ID_A, Action.SPEAK, S), allow(ID_B, Action.VIEW, R),
        allow(ANYONE, Action.SPEAK, R)])
    sent: list[str] = []
    sa.event.listen(engine.sync_engine, "before_cursor_execute",
                    lambda *told: sent.append(told[2]))
    store = RecordGrantStore(engine)
    questions = [Question(sender, False, action, one.address) for sender, action, one in
                 itertools.product((None, ID_A, ID_B, ID_C), Action, TREE.registered())]
    together = await store.ask(questions, TREE)
    assert len(sent) == 1
    alone = [(await store.ask([question], TREE))[0] for question in questions]
    assert list(together) == alone
    assert {answer.verdict for answer in together} == {Verdict.ALLOWED, Verdict.DENIED}


async def test_what_the_tree_alone_denies_asks_the_database_nothing() -> None:
    engine = create_sql_engine(NOBODY_AT_HOME)
    try:
        store = RecordGrantStore(engine)
        assert await store.ask([], TREE) == ()
        answer, = await store.ask([ask(ID_A, Action.SPEAK, NOWHERE)], TREE)
        assert answer.verdict is Verdict.DENIED
    finally:
        await engine.dispose()


@pytest.mark.parametrize("cause", ["no server", "a server that does not answer"])
async def test_a_database_that_does_not_answer_is_neither_yes_nor_no(engine, cause) -> None:
    await _record(engine, [allow(ID_A, Action.SPEAK, R), deny(ID_B, Action.SPEAK, R)])
    asked = [ask(ID_A, Action.SPEAK, R), ask(ID_B, Action.SPEAK, R),
             ask(None, Action.MANAGE_ROOMS, R)]
    expected = [Verdict.UNAVAILABLE, Verdict.UNAVAILABLE, Verdict.DENIED]
    if cause == "no server":
        away = create_sql_engine(NOBODY_AT_HOME)
        try:
            answers = await RecordGrantStore(away).ask(asked, TREE)
        finally:
            await away.dispose()
    else:
        store = RecordGrantStore(engine, answer_seconds=0.3)
        async with engine.begin() as conn:
            await conn.execute(sa.text("LOCK TABLE access_statement IN ACCESS EXCLUSIVE MODE"))
            answers = await store.ask(asked, TREE)
        # Asked again once it answers, it says what stands: nothing of the failure is kept.
        assert (await store.ask(asked, TREE))[0].allowed
    assert [answer.verdict for answer in answers] == expected


def _while_it_reads(engine: AsyncEngine, act: Callable[[], None]) -> None:
    """`act` once, after the questions were taken and before the database has answered."""
    sa.event.listen(
        engine.sync_engine, "before_cursor_execute", lambda *_told: act(), once=True)


async def test_a_tree_that_moves_while_the_record_is_read_opens_nothing(engine) -> None:
    """Denied where the room was and denied where it goes: the read knows only the first."""
    tree = RegistryDescription(TREE.resources, U)
    await _record(engine, [
        allow(ID_A, Action.SPEAK, U), deny(ID_A, Action.SPEAK, S), deny(ID_A, Action.SPEAK, S2)])
    _while_it_reads(engine, lambda: tree._index.update({R: RegisteredResource(R, S2)}))
    store, asked = RecordGrantStore(engine), [ask(ID_A, Action.SPEAK, R)]
    assert (await store.ask(asked, tree))[0].verdict is Verdict.DENIED
    assert tree.lookup(R) == RegisteredResource(R, S2)
    assert (await store.ask(asked, tree))[0].verdict is Verdict.DENIED


async def test_a_room_registered_while_the_record_is_read_was_not_there_yet(engine) -> None:
    tree = RegistryDescription(TREE.resources, U)
    await _record(engine, [allow(ID_A, Action.SPEAK, U), deny(ID_A, Action.SPEAK, NOWHERE)])
    _while_it_reads(engine, lambda: tree._index.update({NOWHERE: RegisteredResource(NOWHERE, U)}))
    # The second question is what has the statements on the unit read.
    asked = [ask(ID_A, Action.SPEAK, NOWHERE), ask(ID_A, Action.SPEAK, R)]
    store = RecordGrantStore(engine)
    for _ in range(2):  # not registered yet, and then denied by its own statement
        assert [answer.verdict for answer in await store.ask(asked, tree)] == [
            Verdict.DENIED, Verdict.ALLOWED]
    assert tree.lookup(NOWHERE) is not None


async def _retire(engine: AsyncEngine, former: Identity, survivor: Identity) -> None:
    """The first half of a link: the statements are moved by the second."""
    async with engine.begin() as conn:
        await conn.execute(sa.delete(MANAGED_PERSON).where(
            MANAGED_PERSON.c.person_id == former.id))
        await conn.execute(sa.insert(MANAGED_ALIAS).values(
            former_person_id=former.id, person_id=survivor.id))


async def test_an_id_linked_away_since_the_caller_looked_is_who_it_became(engine) -> None:
    store = RecordGrantStore(engine)
    await _record(engine, [
        allow(ANYONE, Action.SPEAK, R), deny(ID_A, Action.SPEAK, R), allow(ID_A, Action.VIEW, R2),
        allow(ID_A, Action.DIRECT, U)])
    asked = [ask(ID_B, Action.SPEAK, R), ask(ID_B, Action.VIEW, R2),
             ask(ID_B, Action.SPEAK, direct_room(ID_B))]
    before = [Verdict.ALLOWED, Verdict.DENIED, Verdict.DENIED]
    assert [answer.verdict for answer in await store.ask(asked, TREE)] == before
    await _retire(engine, ID_B, ID_A)
    linked = [Verdict.DENIED, Verdict.ALLOWED, Verdict.ALLOWED]
    assert [answer.verdict for answer in await store.ask(asked, TREE)] == linked
    assert await everybody_on_record(engine) == Everybody(
        {ID_A.id: False, ID_C.id: False}, frozenset({ID_B.id}))
    # Both ids at once, and somebody else beside them: each gets its own answer.
    both = [ask(who, Action.VIEW, R2) for who in (ID_A, ID_B, ID_C)]
    assert [answer.allowed for answer in await store.ask(both, TREE)] == [True, True, False]


async def test_whoever_is_suspended_is_so_under_every_id_they_had(engine) -> None:
    store = RecordGrantStore(engine)
    await _record(engine, [allow(ANYONE, Action.SPEAK, R)])
    await _retire(engine, ID_B, ID_A)
    await _suspend(engine, ID_A)
    asked = [ask(who, Action.SPEAK, R) for who in (ID_A, ID_B, ID_C, None)]
    assert [answer.allowed for answer in await store.ask(asked, TREE)] == [
        False, False, True, True]


async def test_a_state_of_a_person_that_this_version_does_not_know_closes(engine) -> None:
    store, asked = RecordGrantStore(engine), [ask(who, Action.SPEAK, R) for who in (ID_A, ID_B)]
    await _record(engine, [allow(ANYONE, Action.SPEAK, R)])
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE managed_person DROP CONSTRAINT ck_managed_person_lifecycle"))
    await _suspend(engine, ID_A, "later")
    assert [answer.allowed for answer in await store.ask(asked, TREE)] == [False, True]
    assert (await everybody_on_record(engine)).suspended[ID_A.id]


async def test_what_still_stands_on_a_former_id_is_the_survivors(engine) -> None:
    """Between the two halves of a link: a deny that has not been moved yet is not lost."""
    store = RecordGrantStore(engine)
    await _record(engine, [
        allow(ANYONE, Action.SPEAK, R), deny(ID_B, Action.SPEAK, R), allow(ID_B, Action.VIEW, R2)])
    await _retire(engine, ID_B, ID_A)
    asked = [ask(ID_A, Action.SPEAK, R), ask(ID_A, Action.VIEW, R2)]
    assert [answer.verdict for answer in await store.ask(asked, TREE)] == [
        Verdict.DENIED, Verdict.ALLOWED]


async def test_a_row_the_contract_cannot_read_answers_nobody_it_may_be_about(engine) -> None:
    await _record(engine, [allow(ANYONE, Action.SPEAK, R), allow(ID_B, Action.VIEW, R)])
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE access_statement DROP CONSTRAINT ck_access_statement_effect"))
        await conn.execute(sa.insert(ACCESS_STATEMENT).values(
            **{**statement_values(deny(ID_A, Action.SPEAK, R)), "effect": "later"},
            operation_id="test"))
    store = RecordGrantStore(engine)
    answers = await store.ask([ask(ID_A, Action.SPEAK, R), ask(ID_A, Action.DIRECT, R)], TREE)
    assert [answer.verdict for answer in answers] == [Verdict.UNAVAILABLE, Verdict.DENIED]
    assert (await store.ask([ask(ID_B, Action.VIEW, R)], TREE))[0].allowed  # it is not about B


async def test_a_fault_of_the_driver_itself_is_unavailable(engine, monkeypatch) -> None:
    """SQLAlchemy does not make its own error of what the driver raises while rows stream in."""
    await _record(engine, [allow(ANYONE, Action.SPEAK, R)])

    def _breaks(*_told: object) -> None:
        raise InterfaceError("the connection was closed in the middle of a row")

    monkeypatch.setattr("nora.people.adapters.record_grant_store._statement", _breaks)
    answer, = await RecordGrantStore(engine).ask([ask(None, Action.SPEAK, R)], TREE)
    assert answer.verdict is Verdict.UNAVAILABLE
