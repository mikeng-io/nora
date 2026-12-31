"""In-memory `GrantStore` test double that evaluates through `access_contract.evaluate`."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Protocol

from nora.domain.access_contract import (
    Question,
    ResourceAddress,
    ResourceRegistry,
    Statement,
    evaluate,
    resolve_question,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import CheckResult, allowed, check_denied, check_unavailable
from nora.testing.statement_record import FakeStatementRecord


class _Record(Protocol):
    async def all_statements(self) -> Collection[Statement]: ...


class FakeGrantStore:
    """Contract-bound `GrantStore` over any statement record, with a switchable outage."""

    def __init__(self, statements: _Record) -> None:
        self.statements = statements
        self.down: bool = False

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        asked = [one for one in questions if resolve_question(one, registry) is not None]
        if not asked:
            return tuple(check_denied() for _ in questions)
        held = () if self.down else await self.statements.all_statements()
        return tuple(
            check_denied() if one not in asked
            else check_unavailable("store-down") if self.down
            else allowed() if evaluate(one, held, registry) is ContractVerdict.ALLOWED
            else check_denied()
            for one in questions)


def fake_access() -> tuple[FakeStatementRecord, FakeGrantStore]:
    """An empty statement record, and the grant store that answers from it."""
    statements = FakeStatementRecord()
    return statements, FakeGrantStore(statements)


def taken_back(grants: FakeGrantStore, place: ResourceAddress) -> None:
    """Every statement on `place` goes at once, as another process would have it."""
    assert isinstance(grants.statements, FakeStatementRecord)
    grants.statements.statements = {
        one for one in grants.statements.statements if one.resource != place}
