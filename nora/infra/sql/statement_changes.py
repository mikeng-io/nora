"""What changed in the statements on some resources, from the history the database keeps of every
row, with each subject as the identity it now is."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema import ROW_HISTORY
from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_ALIAS,
    MANAGED_OPERATION,
    MANAGED_PERSON,
)
from nora.infra.sql.statement_reads import SubjectsWhere, placed


@dataclass(frozen=True)
class ChangeRow:
    """`holder` is None for *anyone*; `given` is false for one taken back. `operation_id` is None
    where the history does not say what took it back, `by` where it does not say who asked."""

    holder: str | None
    name: str
    kind: str
    key: str
    action: str
    effect: str
    source: str
    given: bool
    at: datetime
    operation_id: str | None
    by: str | None
    by_name: str


_H = ROW_HISTORY
_OWN = MANAGED_PERSON.alias("own")
_NAMED = MANAGED_PERSON.alias("named")
_ASKED = MANAGED_PERSON.alias("asked")
_ASKED_BEFORE = MANAGED_ALIAS.alias("asked_before")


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
            image["operation_id"].astext.label("operation"),
            # Only a row about to be taken back is ever updated: to the operation that does it.
            sa.case((_H.c.op == "update", image["operation_id"].astext)).label("ending"),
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
        *same(held), held.c.since, held.c.until, held.c.operation, held.c.ending,
        sa.case((held.c.since <= reached, 0), else_=1).label("starts")).cte("marked")
    numbered = sa.select(
        *same(marked), marked.c.since, marked.c.until, marked.c.operation, marked.c.ending,
        sa.func.sum(marked.c.starts).over(
            partition_by=same(marked), order_by=(marked.c.since, marked.c.until),
            rows=(None, 0)).label("stretch"),
    ).cte("numbered")
    stretch = (
        sa.select(*same(numbered), sa.func.min(numbered.c.since).label("since"),
                  sa.func.max(numbered.c.until).label("until"),
                  sa.func.array_agg(aggregate_order_by(
                      numbered.c.operation, numbered.c.since, numbered.c.until))[1]
                  .label("began"),
                  sa.func.array_agg(aggregate_order_by(
                      numbered.c.ending, numbered.c.until.desc(), numbered.c.since.desc()))[1]
                  .label("ended"))
        .group_by(*same(numbered), numbered.c.stretch).cte("stretch")
    )
    change = sa.union_all(
        sa.select(*same(stretch), sa.true().label("given"), stretch.c.since.label("at"),
                  stretch.c.began.label("operation")),
        sa.select(*same(stretch), sa.false().label("given"), stretch.c.until.label("at"),
                  stretch.c.ended.label("operation"))
        .where(sa.func.isfinite(stretch.c.until)),
    ).subquery("change")
    by = sa.func.coalesce(_ASKED_BEFORE.c.person_id, MANAGED_OPERATION.c.actor)
    query = (
        sa.select(*same(change), change.c.given, change.c.at, change.c.operation, by.label("by"),
                  sa.func.coalesce(_NAMED.c.display_name, "").label("name"),
                  sa.func.coalesce(_ASKED.c.display_name, "").label("by_name"))
        .select_from(
            change.outerjoin(_NAMED, _NAMED.c.person_id == change.c.holder)
            .outerjoin(MANAGED_OPERATION, MANAGED_OPERATION.c.operation_id == change.c.operation)
            .outerjoin(_ASKED_BEFORE,
                       _ASKED_BEFORE.c.former_person_id == MANAGED_OPERATION.c.actor)
            .outerjoin(_ASKED, _ASKED.c.person_id == by))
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
        ChangeRow(r.holder, r.name, r.kind, r.key, r.action, r.effect, r.source, r.given, r.at,
                  r.operation, r.by, r.by_name)
        for r in rows)
