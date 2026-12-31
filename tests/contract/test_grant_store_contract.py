"""Shared contract for `GrantStore`: `FakeGrantStore` and `RecordGrantStore` over real Postgres give
the access contract's answer to every conformance case. What only Postgres can promise is in
`test_record_grant_store.py`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass

import pytest
import sqlalchemy as sa

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    Statement,
    derived_from,
    evaluate,
    expand,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import OutcomeStatus, Verdict
from nora.domain.resource_registry import INSTANCE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_managed import MANAGED_PERSON
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people import GrantStore, RecordGrantStore, StatementRecord
from nora.testing.access_conformance import (
    ID_A,
    ID_B,
    ID_C,
    NOWHERE,
    R2,
    TREE,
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
from nora.testing.grant_store import fake_access

MANY = [Identity(f"batch-person-{i}") for i in range(130)]


@dataclass
class _Harness:
    statements: StatementRecord
    store: GrantStore

    async def hold(self, statements: Iterable[Statement]) -> None:
        done = await self.statements.change(
            release=await self.statements.all_statements(), add=statements, operation_id="test")
        assert done.status is OutcomeStatus.COMPLETE, done


@pytest.fixture(params=["fake", "record"])
async def harness(request: pytest.FixtureRequest, clean_pg_url: str) -> AsyncIterator[_Harness]:
    if request.param == "fake":
        yield _Harness(*fake_access())
        return
    engine = create_sql_engine(clean_pg_url)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(MANAGED_PERSON), [
            {"person_id": one.id} for one in (ID_A, ID_B, ID_C, *MANY)])
    try:
        yield _Harness(SqlStatementRecord(engine), RecordGrantStore(engine))
    finally:
        await engine.dispose()


def _expected(verdict: ContractVerdict) -> Verdict:
    return Verdict.ALLOWED if verdict is ContractVerdict.ALLOWED else Verdict.DENIED


def _retiring(registry: RegistryDescription, *retired: ResourceAddress) -> RegistryDescription:
    return RegistryDescription(
        tuple(RegisteredResource(r.address, r.parent, r.address in retired)
              for r in registry.resources),
        registry.primary)


async def test_every_verdict_case_is_answered_as_the_contract_says(harness: _Harness) -> None:
    wrong = []
    for case in VERDICT_CASES:
        await harness.hold(
            expand(case.listings, case.registry).statements | set(case.statements))
        answer, = await harness.store.ask([case.question], case.registry)
        if answer.verdict is not _expected(case.expected):
            wrong.append((case.group.name, case.name, answer))
    assert not wrong


async def test_suspended_retired_and_an_identity_called_anyone_follow_the_contract(
    harness: _Harness,
) -> None:
    called_anyone = Identity("anyone")
    await harness.hold((
        allow(ID_A, Action.SPEAK, INSTANCE), allow(ANYONE, Action.SPEAK, INSTANCE),
        allow(ID_A, Action.DIRECT, U), allow(called_anyone, Action.VIEW, R)))
    answers = await harness.store.ask([
        Question(ID_A, True, Action.SPEAK, R),
        Question(ID_A, True, Action.DIRECT, U),
        Question(ID_A, True, Action.SPEAK, direct_room(ID_A)),
        ask(called_anyone, Action.VIEW, R),
        ask(ID_B, Action.VIEW, R),
        ask(None, Action.VIEW, R),
    ], TREE)
    assert [one.allowed for one in answers] == [False, False, False, True, False, False]

    # A statement on a retired place counts for nothing; one on the instance still reaches below.
    await harness.hold((allow(ID_A, Action.SPEAK, INSTANCE), deny(ID_A, Action.SPEAK, S)))
    assert (await harness.store.ask([ask(ID_A, Action.SPEAK, R)], _retiring(TREE, S)))[0].allowed
    await harness.hold((allow(ID_A, Action.DIRECT, U), deny(ID_A, Action.DIRECT, INSTANCE)))
    assert (await harness.store.ask(
        [ask(ID_A, Action.DIRECT, U)], _retiring(TREE, INSTANCE)))[0].allowed
    for question, retired in (
            (ask(ID_A, Action.SPEAK, R), R), (ask(ID_A, Action.SPEAK, direct_room(ID_A)), U)):
        answer, = await harness.store.ask([question], _retiring(TREE, retired))
        assert answer.verdict is Verdict.DENIED


async def test_many_questions_are_answered_in_their_order(harness: _Harness) -> None:
    held: list[Statement] = [
        allow(ANYONE, Action.SPEAK, S),
        allow(ID_A, Action.DIRECT, U),
        allow(ID_A, Action.MANAGE_GRANTS, INSTANCE),
        deny(ID_B, Action.SPEAK, R),
        *(allow(person, Action.VIEW, R) for person in MANY[::2]),
        *(deny(person, Action.SPEAK, R) for person in MANY[::3]),
    ]
    await harness.hold(held)
    questions: list[Question] = [
        Question(ID_A, True, Action.SPEAK, R),
        ask(ID_A, Action.SPEAK, NOWHERE),
        ask(None, Action.SPEAK, R),
        ask(ID_A, Action.SPEAK, direct_room(ID_A)),
        ask(ID_B, Action.SPEAK, direct_room(ID_A)),
        ask(ID_A, Action.MANAGE_GRANTS, R2),
        ask(ID_B, Action.SPEAK, R),
        *(ask(person, action, R) for person in MANY for action in (Action.SPEAK, Action.VIEW)),
    ]
    answers = await harness.store.ask(questions, TREE)
    assert [one.verdict for one in answers] == [
        _expected(evaluate(question, held, TREE)) for question in questions]


async def test_what_two_sources_hold_stands_until_both_let_go(harness: _Harness) -> None:
    own = allow(ID_A, Action.SPEAK, S)
    listed = Statement(ID_A, Action.SPEAK, S, own.effect, derived_from("discord:g1"))
    question = [ask(ID_A, Action.SPEAK, R)]
    await harness.hold((own, listed))
    for released, still in ((listed, True), (own, False)):
        await harness.statements.change(release=(released,), operation_id="released")
        assert (await harness.store.ask(question, TREE))[0].allowed is still
