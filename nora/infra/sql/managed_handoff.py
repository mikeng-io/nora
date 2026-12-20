"""Inspect underlying managed rows for installation ownership because ordinary reader views can
hide suspended people and falsely imply an empty target.
"""

from __future__ import annotations

from typing import TypedDict

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.managed import (
    ManagedAccount,
    ManagedError,
    ManagedPerson,
    OperationRecord,
    Outcome,
    complete,
    denied,
)
from nora.infra.sql.managed_registration import _bind_account, _insert_person
from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_ACCOUNT,
    MANAGED_ALIAS,
    MANAGED_AUTHORITY_BLOCK,
    MANAGED_IDENTIFIER,
    MANAGED_IDENTITY_HOLD,
    MANAGED_LINK_DECISION,
    MANAGED_LINK_DELIVERY,
    MANAGED_LINK_REQUEST,
    MANAGED_MEMBERSHIP,
    MANAGED_MEMBERSHIP_SUPPORT,
    MANAGED_OPERATION,
    MANAGED_PERSON,
    MANAGED_SCOPED_NAME,
)


class AdmissionRows(TypedDict):
    """The claim-proof projection — one field per managed table."""
    persons: frozenset[tuple[str, str, bool]]
    accounts: frozenset[tuple[str, str, str]]
    identifiers: frozenset[tuple[str, str, str]]
    aliases: frozenset[tuple[str, str]]
    memberships: frozenset[tuple[str, str, str, str]]
    supports: frozenset[tuple[str, str, str, str]]
    statements: frozenset[tuple[str | None, str, str, str, str, str]]
    operations: frozenset[tuple[str, str, str]]
    holds: frozenset[tuple[str, str]]
    blocks: int
    link_rows: int
    scoped_names: int


async def admission_facts(engine: AsyncEngine) -> AdmissionRows:
    """Read complete claim evidence under the gate that serializes managed writers so the
    snapshot reflects the protected state.
    """
    async with engine.connect() as conn:
        persons = (await conn.execute(sa.select(
            MANAGED_PERSON.c.person_id,
            MANAGED_PERSON.c.lifecycle,
            MANAGED_PERSON.c.kratos_identity_id,
        ))).all()
        accounts = (await conn.execute(sa.select(
            MANAGED_ACCOUNT.c.account_id,
            MANAGED_ACCOUNT.c.person_id,
            MANAGED_ACCOUNT.c.state,
        ))).all()
        identifiers = (await conn.execute(sa.select(
            MANAGED_IDENTIFIER.c.platform,
            MANAGED_IDENTIFIER.c.kind,
            MANAGED_IDENTIFIER.c.value,
        ))).all()
        aliases = (await conn.execute(sa.select(
            MANAGED_ALIAS.c.former_person_id,
            MANAGED_ALIAS.c.person_id,
        ))).all()
        memberships = (await conn.execute(sa.select(
            MANAGED_MEMBERSHIP.c.person_id,
            MANAGED_MEMBERSHIP.c.scope_kind,
            MANAGED_MEMBERSHIP.c.scope_id,
            MANAGED_MEMBERSHIP.c.state,
        ))).all()
        supports = (await conn.execute(sa.select(
            MANAGED_MEMBERSHIP_SUPPORT.c.person_id,
            MANAGED_MEMBERSHIP_SUPPORT.c.scope_kind,
            MANAGED_MEMBERSHIP_SUPPORT.c.scope_id,
            MANAGED_MEMBERSHIP_SUPPORT.c.source,
        ))).all()
        statements = (await conn.execute(sa.select(
            ACCESS_STATEMENT.c.subject_id,
            ACCESS_STATEMENT.c.action,
            ACCESS_STATEMENT.c.resource_kind,
            ACCESS_STATEMENT.c.resource_key,
            ACCESS_STATEMENT.c.effect,
            ACCESS_STATEMENT.c.source,
        ))).all()
        operations = (await conn.execute(sa.select(
            MANAGED_OPERATION.c.operation_id,
            MANAGED_OPERATION.c.kind,
            MANAGED_OPERATION.c.state,
        ))).all()
        holds = (await conn.execute(sa.select(
            MANAGED_IDENTITY_HOLD.c.person_id,
            MANAGED_IDENTITY_HOLD.c.operation_id,
        ))).all()
        link_rows = 0
        for table in (MANAGED_LINK_REQUEST, MANAGED_LINK_DECISION, MANAGED_LINK_DELIVERY):
            link_rows += int(await conn.scalar(
                sa.select(sa.func.count()).select_from(table)) or 0)
        return {
            "persons": frozenset(
                (row.person_id, row.lifecycle, row.kratos_identity_id is not None)
                for row in persons
            ),
            "accounts": frozenset(
                (row.account_id, row.person_id, row.state) for row in accounts
            ),
            "identifiers": frozenset(
                (row.platform, row.kind, row.value) for row in identifiers
            ),
            "aliases": frozenset(
                (row.former_person_id, row.person_id) for row in aliases
            ),
            "memberships": frozenset(
                (row.person_id, row.scope_kind, row.scope_id, row.state)
                for row in memberships
            ),
            "supports": frozenset(
                (row.person_id, row.scope_kind, row.scope_id, row.source)
                for row in supports
            ),
            "statements": frozenset(
                (
                    row.subject_id,
                    row.action,
                    row.resource_kind,
                    row.resource_key,
                    row.effect,
                    row.source,
                )
                for row in statements
            ),
            "operations": frozenset(
                (row.operation_id, row.kind, row.state) for row in operations
            ),
            "holds": frozenset(
                (row.person_id, row.operation_id) for row in holds
            ),
            "blocks": int(await conn.scalar(
                sa.select(sa.func.count()).select_from(MANAGED_AUTHORITY_BLOCK)
            ) or 0),
            "link_rows": link_rows,
            "scoped_names": int(await conn.scalar(
                sa.select(sa.func.count()).select_from(MANAGED_SCOPED_NAME)
            ) or 0),
        }


async def publish_held_person(
    engine: AsyncEngine, *, person: ManagedPerson,
    accounts: tuple[ManagedAccount, ...], operation_id: str,
) -> Outcome:
    """Publish person, accounts and holds together because a partial import could expose an
    unprotected identity.
    """
    if not operation_id.strip():
        raise ManagedError("an identity hold requires an owning operation")
    async with engine.begin() as conn:
        await _insert_person(conn, person)
        for account in accounts:
            await _bind_account(conn, person=person, account=account)
        await conn.execute(pg_insert(MANAGED_IDENTITY_HOLD).values(
            person_id=person.person_id, operation_id=operation_id,
        ).on_conflict_do_nothing())
    return complete()


async def complete_import(
    engine: AsyncEngine, *, record: OperationRecord,
    person_ids: tuple[str, ...],
) -> Outcome:
    """Match operation kind and full effect before completing the journal. Release only this
    import's holds in the same commit because incomplete imports must stay protected.
    """
    async with engine.begin() as conn:
        result = await conn.execute(
            sa.update(MANAGED_OPERATION)
            .where(
                MANAGED_OPERATION.c.operation_id == record.operation_id,
                MANAGED_OPERATION.c.kind == record.kind,
                MANAGED_OPERATION.c.snapshot == dict(record.snapshot),
            )
            .values(
                state=record.state.value,
                steps=dict(record.steps),
                outcome=record.outcome,
                detail=record.detail,
                updated_at=sa.func.now(),
            )
        )
        if not result.rowcount:
            present = await conn.scalar(
                sa.select(MANAGED_OPERATION.c.operation_id).where(
                    MANAGED_OPERATION.c.operation_id == record.operation_id
                )
            )
            return denied(
                "effect-conflict" if present is not None else "absent-operation")
        if person_ids:
            await conn.execute(sa.delete(MANAGED_IDENTITY_HOLD).where(
                MANAGED_IDENTITY_HOLD.c.operation_id == record.operation_id,
                MANAGED_IDENTITY_HOLD.c.person_id.in_(person_ids),
            ))
    return complete()
