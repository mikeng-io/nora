"""In-memory `StatementReads` over the in-memory statement record and binding store."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

from nora.domain.access_contract import (
    ANYONE,
    Identity,
    ResourceAddress,
    Statement,
    Subject,
    statement_row,
)
from nora.domain.managed import AccountState, MembershipState, PersonLifecycle
from nora.domain.managed_ports import (
    HeldStatement,
    HeldSubject,
    KnownPerson,
    PeopleAsked,
    StatementChange,
    SubjectsAsked,
    subject_place,
)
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

    async def people_within(
        self, asked: PeopleAsked, *, after: str | None, limit: int,
    ) -> tuple[KnownPerson, ...] | None:
        rows = await self._rows(
            lambda s: s.action in asked.places.get(s.resource, frozenset()))
        ids = {row.holder.id for row in rows if isinstance(row.holder, Identity)}
        members = [
            m for (_, scope), m in self._bindings.memberships.items()
            if scope in asked.scopes and m.state is MembershipState.MEMBER
        ]
        ids |= {m.person_id for m in members}
        found = [
            KnownPerson(
                person_id=person.person_id, name=person.display_name,
                suspended=person.lifecycle is not PersonLifecycle.ACTIVE,
                seen=tuple(
                    (m.scope, frozenset(
                        self._bindings.supports.get((m.person_id, m.scope), ()) or {m.source}))
                    for m in members if m.person_id == person.person_id),
                accounts=tuple(
                    a for a in self._bindings.accounts.values()
                    if a.person_id == person.person_id and a.state is AccountState.BOUND),
            )
            for person in self._bindings.people.values()
            if person.person_id in ids
            and (asked.text is None or asked.text.lower() in person.display_name.lower())
        ]
        found.sort(key=lambda p: subject_place(Identity(p.person_id), p.name))
        if after is not None:
            place = next((n for n, p in enumerate(found) if p.person_id == after), None)
            if place is None:
                return None
            found = found[place + 1:]
        return tuple(found[:limit])

    async def _asked_by(self, operation_id: str) -> tuple[Identity | None, str]:
        record = await self._bindings.operation(operation_id)
        if record is None or record.actor is None:
            return None, ""
        by = await self._bindings.canonical_person(record.actor) or record.actor
        person = await self._bindings.person(by)
        return Identity(by), person.display_name if person is not None else ""

    async def changes_of(
        self, asked: SubjectsAsked, *, before: datetime | None, skip: int, limit: int,
    ) -> tuple[StatementChange, ...]:
        if self.down:
            raise RuntimeError("fake statement reads are down")
        self.queries += 1

        async def now_is(statements: set[Statement]) -> set[Statement]:
            rows = [await self._held(s) for s in statements]
            return {replace(row.statement, subject=row.holder) for row in rows}

        stood: set[Statement] = set()
        found: list[StatementChange] = []
        for at, released, added, operation_id in self._statements.log:
            by, by_name = await self._asked_by(operation_id)
            was = await now_is(stood)
            stood = (stood - released) | added
            now = await now_is(stood)
            for statement in was ^ now:
                if statement.action in asked.places.get(statement.resource, frozenset()) and (
                        asked.person is None or statement.subject == asked.person):
                    held = await self._held(statement)
                    found.append(StatementChange(
                        held.holder, held.name, statement, statement in now, at,
                        by, by_name, operation_id))
        found.sort(key=lambda c: (statement_row(c.statement), c.given))
        found.sort(key=lambda c: c.at, reverse=True)
        kept = [c for c in found if before is None or c.at <= before]
        return tuple(kept[skip:skip + limit])
