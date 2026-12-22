"""In-memory `StatementReads` over the in-memory statement record and binding store."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from nora.domain.access_contract import (
    ANYONE,
    Identity,
    ResourceAddress,
    Statement,
    Subject,
    statement_row,
)
from nora.domain.managed_ports import HeldStatement, HeldSubject, SubjectsAsked, subject_place
from nora.testing.managed import FakeBindingStore
from nora.testing.statement_record import FakeStatementRecord

RECORDED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakeStatementReads:
    """Contract-bound double of `SqlStatementReads`; `since` sets a row's recording time and
    `queries` counts the reads, as the statements one would send."""

    def __init__(self, statements: FakeStatementRecord, bindings: FakeBindingStore) -> None:
        self._statements = statements
        self._bindings = bindings
        self.since: dict[Statement, datetime] = {}
        self.down = False
        self.asked: list[ResourceAddress] = []
        self.queries = 0

    async def _held(self, statement: Statement) -> HeldStatement:
        holder: Subject = ANYONE
        name = ""
        if isinstance(statement.subject, Identity):
            subject_id = statement.subject.id
            holder = Identity(await self._bindings.canonical_person(subject_id) or subject_id)
            person = await self._bindings.person(subject_id)
            name = person.display_name if person is not None else ""
        return HeldStatement(statement, holder, name, self.since.get(statement, RECORDED_AT))

    async def _rows(self, keep: Callable[[Statement], bool]) -> list[HeldStatement]:
        if self.down:
            raise RuntimeError("fake statement reads are down")
        self.queries += 1
        return [
            await self._held(statement)
            for statement in sorted(self._statements.statements, key=statement_row)
            if keep(statement)
        ]

    async def statements_on(self, resource: ResourceAddress) -> tuple[HeldStatement, ...]:
        self.asked.append(resource)
        return tuple(await self._rows(lambda statement: statement.resource == resource))

    async def _named(self, asked: SubjectsAsked) -> list[HeldStatement]:
        def placed(statement: Statement) -> bool:
            return statement.action in asked.places.get(statement.resource, frozenset())

        named = []
        for row in await self._rows(placed):
            if asked.person is not None and row.holder != asked.person:
                continue
            if asked.text is not None and asked.text.lower() not in row.name.lower():
                continue
            named.append(row)
        return named

    async def subjects_within(
        self, asked: SubjectsAsked, *, after: Subject | None, limit: int,
    ) -> tuple[HeldSubject, ...] | None:
        held: dict[Subject, tuple[str, set[tuple[object, ...]]]] = {}
        for row in await self._named(asked):
            s = row.statement
            held.setdefault(row.holder, (row.name, set()))[1].add((s.resource, s.action, s.effect))
        found = sorted(
            (HeldSubject(holder, name, len(kinds)) for holder, (name, kinds) in held.items()),
            # Unlike Postgres' lower(): `İ` folds to two code points, and a final `Σ` to `ς`.
            key=lambda item: subject_place(item.holder, item.name),
        )
        if after is not None:
            mark = next((item for item in found if item.holder == after), None)
            if mark is None:
                return None
            place = subject_place(mark.holder, mark.name)
            found = [item for item in found if subject_place(item.holder, item.name) > place]
        return tuple(found[:limit])

    async def statements_of(
        self, asked: SubjectsAsked, holders: tuple[Subject, ...],
    ) -> tuple[HeldStatement, ...]:
        return tuple(row for row in await self._named(asked) if row.holder in holders)
