"""PostgreSQL `StatementRecord`."""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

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
    statement_row,
)
from nora.domain.changes import Change, management_notice
from nora.domain.managed import Outcome, complete, denied
from nora.infra.sql.changes import publish
from nora.infra.sql.one_change import Joining
from nora.infra.sql.schema_managed import ACCESS_STATEMENT

_COLUMNS = ("subject_id", "resource_kind", "resource_key", "action", "effect", "source")


def statement_values(statement: Statement) -> dict[str, str | None]:
    """The row's columns; the null subject is *anyone*."""
    subject, *rest = statement_row(statement)
    return dict(zip(_COLUMNS, (subject or None, *rest), strict=True))


def _subject(subject_id: str | None) -> Subject:
    return ANYONE if subject_id is None else Identity(subject_id)


def _told(resource: ResourceAddress, actions: Iterable[Action]) -> Change:
    """The change of statements of `actions` on `resource`; whose they are never travels."""
    return management_notice(
        "changes", "people", "statements", "subjects", resource=resource, actions=actions)


async def write_statements(
    conn: AsyncConnection, *, add: Iterable[Statement] = (), release: Iterable[Statement] = (),
    operation_id: str,
) -> None:
    """`StatementRecord.change` inside the caller's transaction."""
    changed: dict[ResourceAddress, set[Action]] = {}
    for statement in release:
        row = [ACCESS_STATEMENT.c[column].is_not_distinct_from(value)
               for column, value in statement_values(statement).items()]
        # Named first, so that the history of the row keeps what took it back.
        await conn.execute(
            sa.update(ACCESS_STATEMENT).where(*row).values(operation_id=operation_id))
        gone = await conn.execute(sa.delete(ACCESS_STATEMENT).where(*row))
        if gone.rowcount:
            changed.setdefault(statement.resource, set()).add(statement.action)
    for statement in add:
        new = await conn.execute(
            pg_insert(ACCESS_STATEMENT)
            .values(**statement_values(statement), operation_id=operation_id)
            .on_conflict_do_nothing(constraint="uq_access_statement"))
        if new.rowcount:
            changed.setdefault(statement.resource, set()).add(statement.action)
    for resource, actions in changed.items():
        await publish(conn, _told(resource, actions))


class SqlStatementRecord:
    """PostgreSQL `StatementRecord`; `FakeStatementRecord` is its contract-bound test double."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = Joining(engine)

    async def all_statements(self) -> tuple[Statement, ...]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(*(ACCESS_STATEMENT.c[c] for c in _COLUMNS)))).all()
        held = (
            Statement(
                subject=_subject(r.subject_id),
                action=Action(r.action),
                resource=ResourceAddress(ResourceKind(r.resource_kind), r.resource_key),
                effect=Effect(r.effect),
                source=authored() if r.source == "authored" else derived_from(r.source),
            )
            for r in rows
        )
        return tuple(sorted(held, key=statement_row))

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        operation_id: str,
    ) -> Outcome:
        try:
            async with self._engine.begin() as conn:
                await write_statements(
                    conn, add=add, release=release, operation_id=operation_id)
        except IntegrityError:
            return denied("invalid-statement")
        return complete()
