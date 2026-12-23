"""What changed in the statements on one resource, from the history the database keeps of every
row, with each subject as the identity it now is."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema import ROW_HISTORY
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_ALIAS, MANAGED_PERSON


@dataclass(frozen=True)
class ChangeRow:
    """`holder` is None for *anyone*; `given` is false for one taken back."""

    holder: str | None
    name: str
    action: str
    effect: str
    source: str
    given: bool
    at: datetime


_H = ROW_HISTORY
_OWN = MANAGED_PERSON.alias("own")
_NAMED = MANAGED_PERSON.alias("named")


def _held(kind: str, key: str, actions: tuple[str, ...]) -> sa.CTE:
    """Each stretch of time a row stood, under the identity its subject now is. `since` is when
    the transaction that wrote it began, which is what the statement itself says."""
    image = _H.c.image
    subject = image["subject_id"].astext
    holder = sa.case(
        (_OWN.c.person_id.is_not(None), subject),
        else_=sa.func.coalesce(MANAGED_ALIAS.c.person_id, subject),
    )
    return (
        sa.select(
            holder.label("holder"), image["action"].astext.label("action"),
            image["effect"].astext.label("effect"), image["source"].astext.label("source"),
            sa.cast(image["created_at"].astext, sa.DateTime(timezone=True)).label("since"),
            sa.func.coalesce(_H.c.superseded_at, sa.literal_column("'infinity'::timestamptz"))
            .label("until"),
        )
        .select_from(
            _H.outerjoin(_OWN, _OWN.c.person_id == subject)
            .outerjoin(MANAGED_ALIAS, MANAGED_ALIAS.c.former_person_id == subject))
        .where(
            _H.c.table_name == ACCESS_STATEMENT.name, _H.c.op != "delete",
            image["resource_kind"].astext == kind, image["resource_key"].astext == key,
            image["action"].astext.in_(actions),
        )
        .cte("held")
    )


async def changes_on(
    engine: AsyncEngine, kind: str, key: str, actions: tuple[str, ...], *,
    before: datetime | None, skip: int, limit: int,
) -> tuple[ChangeRow, ...]:
    """One query: the stretches that touch are one, so a row moved from an identity to the one
    it became, in one transaction, neither ends nor begins anything."""
    held = _held(kind, key, actions)
    same = (held.c.holder, held.c.action, held.c.effect, held.c.source)
    order = (held.c.since, held.c.until)
    reached = sa.func.max(held.c.until).over(
        partition_by=same, order_by=order, rows=(None, -1))
    marked = sa.select(
        held, sa.case((held.c.since <= reached, 0), else_=1).label("starts")).cte("marked")
    m = marked.c
    numbered = sa.select(
        m.holder, m.action, m.effect, m.source, m.since, m.until,
        sa.func.sum(m.starts).over(
            partition_by=(m.holder, m.action, m.effect, m.source),
            order_by=(m.since, m.until), rows=(None, 0)).label("stretch"),
    ).cte("numbered")
    n = numbered.c
    stretch = (
        sa.select(
            n.holder, n.action, n.effect, n.source,
            sa.func.min(n.since).label("since"), sa.func.max(n.until).label("until"))
        .group_by(n.holder, n.action, n.effect, n.source, n.stretch).cte("stretch")
    )
    s = stretch.c
    columns = (s.holder, s.action, s.effect, s.source)
    change = sa.union_all(
        sa.select(*columns, sa.true().label("given"), s.since.label("at")),
        sa.select(*columns, sa.false().label("given"), s.until.label("at"))
        .where(sa.func.isfinite(s.until)),
    ).subquery("change")
    c = change.c
    query = (
        sa.select(
            c.holder, c.action, c.effect, c.source, c.given, c.at,
            sa.func.coalesce(_NAMED.c.display_name, "").label("name"))
        .select_from(change.outerjoin(_NAMED, _NAMED.c.person_id == c.holder))
        .order_by(
            c.at.desc(), sa.collate(sa.func.coalesce(c.holder, ""), "C"),
            sa.collate(c.action, "C"), sa.collate(c.effect, "C"), sa.collate(c.source, "C"),
            c.given)
        .offset(skip).limit(limit)
    )
    if before is not None:
        query = query.where(c.at <= before)
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    return tuple(
        ChangeRow(r.holder, r.name, r.action, r.effect, r.source, r.given, r.at) for r in rows)
