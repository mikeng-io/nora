"""Selected identity families and canonical transcript views; Record rows stay original."""

from collections.abc import Awaitable, Callable, Collection, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.identity import BoundAccount, Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    OperationRecord,
    PersonLifecycle,
    PersonStanding,
)
from nora.domain.management import Scope
from nora.infra.sql.managed_rows import _accounts_from, _operation_from, _person_from
from nora.infra.sql.schema_managed import (
    MANAGED_ACCOUNT,
    MANAGED_ALIAS,
    MANAGED_IDENTIFIER,
    MANAGED_IDENTITY_HOLD,
    MANAGED_OPERATION,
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


def _standings_query() -> sa.Select[Any]:
    asked, former = MANAGED_ALIAS.alias("asked").c, MANAGED_ALIAS.alias("former").c
    person, hold = MANAGED_PERSON.c, MANAGED_IDENTITY_HOLD.c
    ids = sa.select(sa.func.unnest(
        sa.bindparam("person_ids", type_=pg.ARRAY(sa.Text))).label("id")).subquery().c
    named = sa.func.coalesce(
        sa.select(asked.person_id).where(asked.former_person_id == ids.id).scalar_subquery(),
        ids.id)
    formers = sa.select(sa.func.array_agg(aggregate_order_by(
        former.former_person_id, former.former_person_id))).where(
            former.person_id == person.person_id).scalar_subquery()
    held = sa.exists().where(hold.person_id.in_((person.person_id, ids.id)))
    return sa.select(MANAGED_PERSON, ids.id.label("asked"), formers.label("formers"),
                     held.label("held")).join_from(ids.id.table, MANAGED_PERSON,
                                                   person.person_id == named)


#: Built once: every check of a person asks it, and building it costs more than sending it.
_STANDINGS = _standings_query()


async def stored_standings(
    engine: AsyncEngine, person_ids: Collection[str],
) -> dict[str, PersonStanding]:
    """Whom each of these ids names, with every former id and any hold, in one snapshot."""
    if not person_ids:
        return {}
    async with engine.connect() as conn:
        rows = await conn.execute(_STANDINGS, {"person_ids": sorted(set(person_ids))})
        return {row.asked: PersonStanding(
                    _person_from(row), (row.person_id, *(row.formers or ())), row.held)
                for row in rows}


async def stored_accounts_on(
    engine: AsyncEngine, platforms: Collection[str],
) -> tuple[BoundAccount, ...]:
    """Every bound account on these platforms whose person is active, in one statement."""
    a, i, p = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c, MANAGED_PERSON.c
    stmt = (
        sa.select(a.account_id, a.person_id, a.platform, a.label, i.kind, i.value)
        .join(MANAGED_IDENTIFIER, i.account_id == a.account_id)
        .join(MANAGED_PERSON, p.person_id == a.person_id)
        .where(a.platform.in_(sorted(platforms)), a.state == AccountState.BOUND.value,
               p.lifecycle == PersonLifecycle.ACTIVE.value)
        .order_by(a.account_id)
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    named: dict[str, set[Identifier]] = {}
    for row in rows:
        named.setdefault(row.account_id, set()).add(
            Identifier(row.platform, row.kind, row.value))
    owners = {row.account_id: row for row in rows}
    return tuple(
        BoundAccount(owners[account_id].person_id, owners[account_id].platform,
                     frozenset(identifiers), label=owners[account_id].label)
        for account_id, identifiers in named.items())


async def stored_ids_on(engine: AsyncEngine, platform: str) -> dict[str, frozenset[str]]:
    """Each person with an account bound on one platform, active or not, and its matchable ids."""
    a, i = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c
    stmt = (sa.select(a.person_id, i.value)
            .join(MANAGED_IDENTIFIER, i.account_id == a.account_id)
            .where(a.platform == platform, a.state == AccountState.BOUND.value))
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).all()
    found: dict[str, set[str]] = {}
    for person_id, value in rows:
        found.setdefault(person_id, set()).add(value)
    return {person_id: frozenset(values) for person_id, values in found.items()}


async def stored_identifiers_of(
    engine: AsyncEngine, person_ids: Sequence[str],
) -> dict[str, frozenset[tuple[str, str]]]:
    """In one read, the `(platform, value)` of every active binding of each canonical person."""
    account, identifier = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(
            account.person_id, account.platform, identifier.value,
        ).join(MANAGED_IDENTIFIER, identifier.account_id == account.account_id).where(
            account.person_id.in_(list(person_ids)),
            account.state == AccountState.BOUND.value))
    found: dict[str, set[tuple[str, str]]] = {}
    for person_id, platform, value in rows:
        found.setdefault(person_id, set()).add((platform, value))
    return {person_id: frozenset(values) for person_id, values in found.items()}


async def stored_bound_accounts(
    engine: AsyncEngine, person_ids: Collection[str],
) -> tuple[ManagedAccount, ...]:
    """Every account bound to one of these people now, by one read; an alias finds none."""
    account, ident = MANAGED_ACCOUNT.c, MANAGED_IDENTIFIER.c
    query = (
        sa.select(MANAGED_ACCOUNT, ident.platform.label("on"), ident.kind, ident.value)
        .outerjoin_from(MANAGED_ACCOUNT, MANAGED_IDENTIFIER,
                        ident.account_id == account.account_id)
        .where(account.person_id.in_(sorted(person_ids)),
               account.state == AccountState.BOUND.value))
    async with engine.connect() as conn:
        return _accounts_from((await conn.execute(query)).all())


async def stored_latest_profile_operation(
    engine: AsyncEngine, person_id: str, *, scope: Scope | None = None,
) -> OperationRecord | None:
    """The newest change of a person's name: the global one, or the one for `scope`."""
    where = [
        MANAGED_OPERATION.c.kind == "update_profile",
        MANAGED_OPERATION.c.snapshot["target_person"].astext == person_id,
    ]
    if scope is None:
        # The holder's global edit carries no profile_scope — a scoped
        # nickname never orders against it.
        where.append(
            ~MANAGED_OPERATION.c.snapshot.has_key("profile_scope"))
    else:
        where += [
            MANAGED_OPERATION.c.snapshot["profile_scope"]["kind"].astext
            == scope.kind.value,
            MANAGED_OPERATION.c.snapshot["profile_scope"]["id"].astext
            == scope.id,
        ]
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                sa.select(MANAGED_OPERATION)
                .where(*where)
                .order_by(
                    MANAGED_OPERATION.c.created_at.desc(),
                    MANAGED_OPERATION.c.operation_id.desc(),
                )
                .limit(1)
            )
        ).fetchone()
        return None if row is None else _operation_from(row)
