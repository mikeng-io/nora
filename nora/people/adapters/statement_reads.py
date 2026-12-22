"""PostgreSQL `StatementReads`: filtered queries in `nora.infra.sql`, none reading the table."""

from __future__ import annotations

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
from nora.domain.managed_ports import HeldStatement, HeldSubject, SubjectsAsked
from nora.infra.sql import statement_reads
from nora.infra.sql.statement_reads import Place, StatementRow, SubjectsWhere


def _held(row: StatementRow, resource: ResourceAddress) -> HeldStatement:
    return HeldStatement(
        statement=Statement(
            subject=ANYONE if row.subject_id is None else Identity(row.subject_id),
            action=Action(row.action),
            resource=resource,
            effect=Effect(row.effect),
            source=authored() if row.source == "authored" else derived_from(row.source),
        ),
        holder=ANYONE if row.holder is None else Identity(row.holder),
        name=row.name,
        since=row.created_at,
    )


def _id(subject: Subject) -> str:
    return subject.id if isinstance(subject, Identity) else ""


def _filter(asked: SubjectsAsked) -> SubjectsWhere:
    return SubjectsWhere(
        places=tuple(
            Place(place.kind.value, place.key, tuple(sorted(a.value for a in actions)))
            for place, actions in asked.places.items() if actions
        ),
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
