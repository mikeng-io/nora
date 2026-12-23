"""Selected identity families and canonical transcript views; Record rows stay original."""

from collections.abc import Awaitable, Callable, Sequence

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.identity import BoundAccount, Identifier
from nora.domain.managed import AccountState, PersonLifecycle
from nora.infra.sql.schema_managed import (
    MANAGED_ACCOUNT,
    MANAGED_ALIAS,
    MANAGED_IDENTIFIER,
    MANAGED_PERSON,
)

IdentityLookup = Callable[[str], Awaitable[Sequence[str] | None]]


async def stored_identity_family(engine: AsyncEngine, person: str) -> tuple[str, ...] | None:
    """Read the canonical identity and reverse aliases in one database snapshot."""
    a, p = MANAGED_ALIAS.c, MANAGED_PERSON.c
    canonical = sa.select(sa.func.coalesce(
        sa.select(a.person_id).where(a.former_person_id == person).scalar_subquery(),
        sa.select(p.person_id).where(p.person_id == person).scalar_subquery(),
    ).label("person_id")).subquery()
    stmt = sa.select(canonical.c.person_id, a.former_person_id).select_from(
        canonical.outerjoin(MANAGED_ALIAS, a.person_id == canonical.c.person_id)
    ).order_by(a.former_person_id)
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    if rows[0].person_id is None:
        return None
    return (rows[0].person_id, *(r.former_person_id for r in rows if r.former_person_id))


async def stored_accounts_on(engine: AsyncEngine, platform: str) -> tuple[BoundAccount, ...]:
    """Every bound account on one platform whose person is active, in one statement."""
    a, i, p = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c, MANAGED_PERSON.c
    stmt = (
        sa.select(a.account_id, a.person_id, a.label, i.kind, i.value)
        .join(MANAGED_IDENTIFIER, i.account_id == a.account_id)
        .join(MANAGED_PERSON, p.person_id == a.person_id)
        .where(a.platform == platform, a.state == AccountState.BOUND.value,
               p.lifecycle == PersonLifecycle.ACTIVE.value)
        .order_by(a.account_id)
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    named: dict[str, set[Identifier]] = {}
    for row in rows:
        named.setdefault(row.account_id, set()).add(Identifier(platform, row.kind, row.value))
    owners = {row.account_id: row for row in rows}
    return tuple(
        BoundAccount(owners[account_id].person_id, platform, frozenset(identifiers),
                     label=owners[account_id].label)
        for account_id, identifiers in named.items())
