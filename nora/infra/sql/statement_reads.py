"""The statements standing on one resource, each with the identity its subject now is."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_ALIAS, MANAGED_PERSON


@dataclass(frozen=True)
class StatementRow:
    """`subject_id` and `holder` are None for *anyone*; `holder` is the subject itself, the
    survivor of a merged subject, or the subject again when neither is on record."""

    subject_id: str | None
    holder: str | None
    name: str
    action: str
    effect: str
    source: str
    created_at: datetime


async def statements_on(engine: AsyncEngine, kind: str, key: str) -> tuple[StatementRow, ...]:
    """One filtered query: no row of another resource is read into the process."""
    own = MANAGED_PERSON.alias("own")
    named = MANAGED_PERSON.alias("named")
    alias = MANAGED_ALIAS
    stmt = ACCESS_STATEMENT
    # An alias points at a live row, one hop, as `_canonical_person` folds it.
    holder = sa.case(
        (own.c.person_id.is_not(None), stmt.c.subject_id),
        else_=sa.func.coalesce(alias.c.person_id, stmt.c.subject_id),
    )
    query = (
        sa.select(
            stmt.c.subject_id, holder.label("holder"),
            sa.func.coalesce(named.c.display_name, "").label("name"),
            stmt.c.action, stmt.c.effect, stmt.c.source, stmt.c.created_at,
        )
        .select_from(
            stmt.outerjoin(own, own.c.person_id == stmt.c.subject_id)
            .outerjoin(alias, alias.c.former_person_id == stmt.c.subject_id)
            .outerjoin(named, named.c.person_id == holder)
        )
        .where(stmt.c.resource_kind == kind, stmt.c.resource_key == key)
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    return tuple(
        StatementRow(r.subject_id, r.holder, r.name, r.action, r.effect, r.source, r.created_at)
        for r in rows
    )
