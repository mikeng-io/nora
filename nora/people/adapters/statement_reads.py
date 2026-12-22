"""PostgreSQL `StatementReads`: one filtered query per resource, in `nora.infra.sql`."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
    derived_from,
)
from nora.infra.sql import statement_reads
from nora.people.domain.statement_reads import HeldStatement


class SqlStatementReads:
    """`FakeStatementReads` is its contract-bound test double."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def statements_on(self, resource: ResourceAddress) -> tuple[HeldStatement, ...]:
        rows = await statement_reads.statements_on(
            self._engine, resource.kind.value, resource.key,
        )
        return tuple(
            HeldStatement(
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
            for row in rows
        )
