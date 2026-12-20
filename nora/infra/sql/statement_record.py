"""PostgreSQL `StatementRecord`: durable access statements and subject-wide narrowing blocks."""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Source,
    SourceKind,
    Statement,
    Subject,
    authored,
    derived_from,
)
from nora.domain.managed import ManagedError, Outcome, complete, denied
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_AUTHORITY_BLOCK

_PG_CHECK_VIOLATION = "23514"


def _encode_source(source: Source) -> str:
    if source.kind is SourceKind.AUTHORED:
        return "authored"
    roster = source.roster or ""
    if roster == "authored":
        raise ManagedError("derived source roster cannot be 'authored'")
    return roster


def _decode_source(value: str) -> Source:
    return authored() if value == "authored" else derived_from(value)


def _subject_id(subject: Subject) -> str | None:
    return None if subject is ANYONE else subject.id


def _is_check_violation(exc: IntegrityError) -> bool:
    orig = getattr(exc, "orig", exc)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return sqlstate == _PG_CHECK_VIOLATION or "CheckViolation" in str(orig)


class SqlStatementRecord:
    """PostgreSQL `StatementRecord`; `FakeStatementRecord` is its contract-bound test double."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def all_statements(self) -> tuple[Statement, ...]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    sa.select(
                        ACCESS_STATEMENT.c.subject_id,
                        ACCESS_STATEMENT.c.action,
                        ACCESS_STATEMENT.c.resource_kind,
                        ACCESS_STATEMENT.c.resource_key,
                        ACCESS_STATEMENT.c.effect,
                        ACCESS_STATEMENT.c.source,
                    ).order_by(
                        ACCESS_STATEMENT.c.subject_id.asc().nulls_first(),
                        ACCESS_STATEMENT.c.resource_kind.asc(),
                        ACCESS_STATEMENT.c.resource_key.asc(),
                        ACCESS_STATEMENT.c.action.asc(),
                        ACCESS_STATEMENT.c.effect.asc(),
                        ACCESS_STATEMENT.c.source.asc(),
                    )
                )
            ).all()
        return tuple(
            Statement(
                subject=ANYONE if r.subject_id is None else Identity(r.subject_id),
                action=Action(r.action),
                resource=ResourceAddress(ResourceKind(r.resource_kind), r.resource_key),
                effect=Effect(r.effect),
                source=_decode_source(r.source),
            )
            for r in rows
        )

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        narrow: Iterable[Subject] = (),
        operation_id: str,
    ) -> Outcome:
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ManagedError("a statement change requires an operation_id")
        to_release = tuple(release)
        to_add = tuple(add)
        to_narrow = tuple(dict.fromkeys(narrow))
        try:
            async with self._engine.begin() as conn:
                for statement in to_release:
                    source = _encode_source(statement.source)
                    subject_cond = (
                        ACCESS_STATEMENT.c.subject_id.is_(None)
                        if statement.subject is ANYONE
                        else ACCESS_STATEMENT.c.subject_id == statement.subject.id
                    )
                    await conn.execute(
                        sa.delete(ACCESS_STATEMENT).where(
                            subject_cond,
                            ACCESS_STATEMENT.c.action == statement.action.value,
                            ACCESS_STATEMENT.c.resource_kind == statement.resource.kind.value,
                            ACCESS_STATEMENT.c.resource_key == statement.resource.key,
                            ACCESS_STATEMENT.c.effect == statement.effect.value,
                            ACCESS_STATEMENT.c.source == source,
                        )
                    )
                for statement in to_add:
                    await conn.execute(
                        pg_insert(ACCESS_STATEMENT)
                        .values(
                            subject_id=_subject_id(statement.subject),
                            action=statement.action.value,
                            resource_kind=statement.resource.kind.value,
                            resource_key=statement.resource.key,
                            effect=statement.effect.value,
                            source=_encode_source(statement.source),
                            operation_id=operation_id,
                        )
                        .on_conflict_do_nothing(constraint="uq_access_statement")
                    )
                for subject in to_narrow:
                    await conn.execute(
                        pg_insert(MANAGED_AUTHORITY_BLOCK)
                        .values(
                            subject_id=_subject_id(subject),
                            operation_id=operation_id,
                        )
                        .on_conflict_do_nothing(
                            constraint="uq_managed_authority_block_subject"
                        )
                    )
        except IntegrityError as exc:
            if _is_check_violation(exc):
                return denied("invalid-statement")
            raise
        return complete()

    async def consolidate(self, *, survivor: str, former: str) -> Outcome:
        if not survivor.strip() or not former.strip():
            raise ManagedError("consolidate requires non-blank survivor and former ids")
        if survivor == former:
            return complete()
        async with self._engine.begin() as conn:
            await conn.execute(
                pg_insert(ACCESS_STATEMENT)
                .from_select(
                    [
                        "subject_id",
                        "action",
                        "resource_kind",
                        "resource_key",
                        "effect",
                        "source",
                        "operation_id",
                        "created_at",
                    ],
                    sa.select(
                        sa.literal(survivor),
                        ACCESS_STATEMENT.c.action,
                        ACCESS_STATEMENT.c.resource_kind,
                        ACCESS_STATEMENT.c.resource_key,
                        ACCESS_STATEMENT.c.effect,
                        ACCESS_STATEMENT.c.source,
                        ACCESS_STATEMENT.c.operation_id,
                        ACCESS_STATEMENT.c.created_at,
                    ).where(ACCESS_STATEMENT.c.subject_id == former),
                )
                .on_conflict_do_nothing(constraint="uq_access_statement")
            )
            await conn.execute(
                sa.delete(ACCESS_STATEMENT).where(
                    ACCESS_STATEMENT.c.subject_id == former
                )
            )
            await conn.execute(
                pg_insert(MANAGED_AUTHORITY_BLOCK)
                .from_select(
                    ["subject_id", "operation_id", "created_at"],
                    sa.select(
                        sa.literal(survivor),
                        MANAGED_AUTHORITY_BLOCK.c.operation_id,
                        MANAGED_AUTHORITY_BLOCK.c.created_at,
                    ).where(MANAGED_AUTHORITY_BLOCK.c.subject_id == former),
                )
                .on_conflict_do_nothing(constraint="uq_managed_authority_block_subject")
            )
            await conn.execute(
                sa.delete(MANAGED_AUTHORITY_BLOCK).where(
                    MANAGED_AUTHORITY_BLOCK.c.subject_id == former
                )
            )
        return complete()

    async def blocked_subjects(self) -> frozenset[Subject]:
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(sa.select(MANAGED_AUTHORITY_BLOCK.c.subject_id))
            ).all()
        return frozenset(
            ANYONE if r.subject_id is None else Identity(r.subject_id) for r in rows
        )

    async def clear_blocks(self) -> Outcome:
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(MANAGED_AUTHORITY_BLOCK))
        return complete()
