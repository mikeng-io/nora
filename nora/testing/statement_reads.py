"""In-memory `StatementReads` over the in-memory statement record and binding store."""

from __future__ import annotations

from datetime import UTC, datetime

from nora.domain.access_contract import (
    ANYONE,
    Identity,
    ResourceAddress,
    Statement,
    Subject,
    statement_row,
)
from nora.domain.managed_ports import HeldStatement
from nora.testing.managed import FakeBindingStore
from nora.testing.statement_record import FakeStatementRecord

RECORDED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakeStatementReads:
    """Contract-bound double of `SqlStatementReads`; `since` sets a row's recording time."""

    def __init__(self, statements: FakeStatementRecord, bindings: FakeBindingStore) -> None:
        self._statements = statements
        self._bindings = bindings
        self.since: dict[Statement, datetime] = {}
        self.down = False
        self.asked: list[ResourceAddress] = []

    async def statements_on(self, resource: ResourceAddress) -> tuple[HeldStatement, ...]:
        if self.down:
            raise RuntimeError("fake statement reads are down")
        self.asked.append(resource)
        held: list[HeldStatement] = []
        for statement in sorted(self._statements.statements, key=statement_row):
            if statement.resource != resource:
                continue
            holder: Subject = ANYONE
            name = ""
            if isinstance(statement.subject, Identity):
                subject_id = statement.subject.id
                holder = Identity(await self._bindings.canonical_person(subject_id) or subject_id)
                person = await self._bindings.person(subject_id)
                name = person.display_name if person is not None else ""
            held.append(HeldStatement(
                statement, holder, name, self.since.get(statement, RECORDED_AT)))
        return tuple(held)
