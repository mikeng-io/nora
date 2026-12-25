"""PostgreSQL `StatementReads`: filtered queries in `nora.infra.sql`, none reading the table."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    Subject,
    authored,
    derived_from,
)
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, PersonLifecycle
from nora.domain.managed_ports import (
    HeldStatement,
    HeldSubject,
    KnownPerson,
    PeopleAsked,
    StatementChange,
    SubjectsAsked,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql import statement_changes, statement_reads
from nora.infra.sql.statement_reads import PersonRow, Place, StatementRow, SubjectsWhere


def _statement(
    subject: str | None, row: StatementRow | statement_changes.ChangeRow,
    resource: ResourceAddress,
) -> Statement:
    return Statement(
        subject=ANYONE if subject is None else Identity(subject), action=Action(row.action),
        resource=resource, effect=Effect(row.effect),
        source=authored() if row.source == "authored" else derived_from(row.source),
    )


def _known(row: PersonRow) -> KnownPerson:
    seen: dict[Scope, set[str]] = {}
    for kind, scope_id, source in row.seen:
        seen.setdefault(Scope(ScopeKind(kind), scope_id), set()).add(source)
    held: dict[tuple[str, str, str | None], set[Identifier]] = {}
    for account_id, platform, label, kind, value in row.identifiers:
        held.setdefault((account_id, platform, label), set()).add(
            Identifier(platform, kind, value))
    return KnownPerson(
        person_id=row.person_id, name=row.name,
        suspended=PersonLifecycle(row.lifecycle) is not PersonLifecycle.ACTIVE,
        seen=tuple((scope, frozenset(sources)) for scope, sources in seen.items()),
        accounts=tuple(
            ManagedAccount(account_id, row.person_id, platform, frozenset(identifiers),
                           AccountState.BOUND, label=label)
            for (account_id, platform, label), identifiers in held.items()),
    )


def _held(row: StatementRow, resource: ResourceAddress) -> HeldStatement:
    return HeldStatement(
        statement=_statement(row.subject_id, row, resource),
        holder=ANYONE if row.holder is None else Identity(row.holder),
        name=row.name,
        since=row.created_at,
    )


def _id(subject: Subject) -> str:
    return subject.id if isinstance(subject, Identity) else ""


def _places(asked: Mapping[ResourceAddress, frozenset[Action]]) -> tuple[Place, ...]:
    return tuple(
        Place(place.kind.value, place.key, tuple(sorted(a.value for a in actions)))
        for place, actions in asked.items() if actions
    )


def _filter(asked: SubjectsAsked) -> SubjectsWhere:
    return SubjectsWhere(
        places=_places(asked.places),
        person=None if asked.person is None else _id(asked.person),
        text=asked.text,
    )


class SqlStatementReads:
    """`FakeStatementReads` is its contract-bound test double."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def statements_on(self, resource: ResourceAddress) -> tuple[HeldStatement, ...]:
        rows = await statement_reads.statements_on(
            self._engine, resource.kind.value, resource.key,
        )
        return tuple(_held(row, resource) for row in rows)

    async def subjects_within(
        self, asked: SubjectsAsked, *, after: Subject | None, limit: int,
    ) -> tuple[HeldSubject, ...] | None:
        rows = await statement_reads.subjects_within(
            self._engine, _filter(asked), after=None if after is None else _id(after),
            limit=limit,
        )
        if rows is None:
            return None
        return tuple(
            HeldSubject(
                ANYONE if row.holder is None else Identity(row.holder), row.name, row.statements)
            for row in rows
        )

    async def statements_of(
        self, asked: SubjectsAsked, holders: tuple[Subject, ...],
    ) -> tuple[HeldStatement, ...]:
        rows = await statement_reads.statements_of(
            self._engine, _filter(asked),
            tuple(h.id if isinstance(h, Identity) else None for h in holders),
        )
        return tuple(
            _held(placed.row, ResourceAddress(ResourceKind(placed.kind), placed.key))
            for placed in rows
        )

    async def people_within(
        self, asked: PeopleAsked, *, after: str | None, limit: int,
    ) -> tuple[KnownPerson, ...] | None:
        rows = await statement_reads.people_within(
            self._engine, tuple(sorted((s.kind.value, s.id) for s in asked.scopes)),
            SubjectsWhere(places=_places(asked.places), text=asked.text), after=after, limit=limit,
        )
        return None if rows is None else tuple(_known(row) for row in rows)

    async def changes_of(
        self, asked: SubjectsAsked, *, before: datetime | None, skip: int, limit: int,
    ) -> tuple[StatementChange, ...]:
        rows = await statement_changes.changes_of(
            self._engine, _filter(asked), before=before, skip=skip, limit=limit)
        return tuple(
            StatementChange(
                holder=ANYONE if row.holder is None else Identity(row.holder), name=row.name,
                statement=_statement(
                    row.holder, row, ResourceAddress(ResourceKind(row.kind), row.key)),
                given=row.given, at=row.at, by=None if row.by is None else Identity(row.by),
                by_name=row.by_name, operation_id=row.operation_id)
            for row in rows
        )
