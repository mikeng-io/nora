"""What changed in the statements on some resources, from the history the database keeps of every
row, with each subject as the identity it now is."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema import ROW_HISTORY
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_ALIAS, MANAGED_PERSON
from nora.infra.sql.statement_reads import SubjectsWhere, placed


@dataclass(frozen=True)
class ChangeRow:
    """`holder` is None for *anyone*; `given` is false for one taken back."""

    holder: str | None
    name: str
    kind: str
    key: str
    action: str
    effect: str
    source: str
    given: bool
    at: datetime


_H = ROW_HISTORY
_OWN = MANAGED_PERSON.alias("own")
_NAMED = MANAGED_PERSON.alias("named")


def _held(asked: SubjectsWhere) -> sa.CTE:
    """Each stretch of time a row stood, under the identity its subject now is."""
    # `since` is when the transaction that wrote the row began, as the statement itself says.
    image = _H.c.image
    subject = image["subject_id"].astext
    holder = sa.case(
        (_OWN.c.person_id.is_not(None), subject),
        else_=sa.func.coalesce(MANAGED_ALIAS.c.person_id, subject),
    )
    where = [
        _H.c.table_name == ACCESS_STATEMENT.name, _H.c.op != "delete",
        placed(asked.places, image["resource_kind"].astext, image["resource_key"].astext,
               image["action"].astext),
    ]
    if asked.person == "":
        where.append(subject.is_(None))
    elif asked.person is not None:
        where.append(holder == asked.person)
    return (
        sa.select(
            holder.label("holder"), image["resource_kind"].astext.label("kind"),
            image["resource_key"].astext.label("key"), image["action"].astext.label("action"),
            image["effect"].astext.label("effect"), image["source"].astext.label("source"),
            sa.cast(image["created_at"].astext, sa.DateTime(timezone=True)).label("since"),
            sa.func.coalesce(_H.c.superseded_at, sa.literal_column("'infinity'::timestamptz"))
            .label("until"),
        )
        .select_from(
            _H.outerjoin(_OWN, _OWN.c.person_id == subject)
            .outerjoin(MANAGED_ALIAS, MANAGED_ALIAS.c.former_person_id == subject))
        .where(*where)
        .cte("held")
    )


async def changes_of(
    engine: AsyncEngine, asked: SubjectsWhere, *, before: datetime | None, skip: int, limit: int,
) -> tuple[ChangeRow, ...]:
    """One query: the stretches that touch are one, so a row moved from an identity to the one
    it became, in one transaction, neither ends nor begins anything. `asked.text` is not read."""
    held = _held(asked)
    names = ("holder", "kind", "key", "action", "effect", "source")

    def same(table: sa.FromClause) -> list[sa.ColumnElement[str]]:
        return [table.c[name] for name in names]

    reached = sa.func.max(held.c.until).over(
        partition_by=same(held), order_by=(held.c.since, held.c.until), rows=(None, -1))
    marked = sa.select(
        *same(held), held.c.since, held.c.until,
        sa.case((held.c.since <= reached, 0), else_=1).label("starts")).cte("marked")
    numbered = sa.select(
        *same(marked), marked.c.since, marked.c.until,
        sa.func.sum(marked.c.starts).over(
            partition_by=same(marked), order_by=(marked.c.since, marked.c.until),
            rows=(None, 0)).label("stretch"),
    ).cte("numbered")
    stretch = (
        sa.select(*same(numbered), sa.func.min(numbered.c.since).label("since"),
                  sa.func.max(numbered.c.until).label("until"))
        .group_by(*same(numbered), numbered.c.stretch).cte("stretch")
    )
    change = sa.union_all(
        sa.select(*same(stretch), sa.true().label("given"), stretch.c.since.label("at")),
        sa.select(*same(stretch), sa.false().label("given"), stretch.c.until.label("at"))
        .where(sa.func.isfinite(stretch.c.until)),
    ).subquery("change")
    query = (
        sa.select(*same(change), change.c.given, change.c.at,
                  sa.func.coalesce(_NAMED.c.display_name, "").label("name"))
        .select_from(change.outerjoin(_NAMED, _NAMED.c.person_id == change.c.holder))
        .order_by(
            change.c.at.desc(),
            *(sa.collate(sa.func.coalesce(column, ""), "C") for column in same(change)),
            change.c.given)
        .offset(skip).limit(limit)
    )
    if before is not None:
        query = query.where(change.c.at <= before)
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    return tuple(
        ChangeRow(r.holder, r.name, r.kind, r.key, r.action, r.effect, r.source, r.given, r.at)
        for r in rows)
