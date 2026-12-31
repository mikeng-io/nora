"""`GrantStore` over Nora's own record: the access contract, asked over the statements and
suspensions of one moment. It keeps no answer and holds no copy."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable, Sequence
from dataclasses import replace

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    EffectiveQuestion,
    Identity,
    Question,
    ResourceAddress,
    ResourceKind,
    ResourceRegistry,
    Statement,
    StatementsByPlace,
    evaluate,
    resolve_question,
)
from nora.domain.access_contract import Verdict as ContractVerdict
from nora.domain.managed import (
    CheckResult,
    Outcome,
    PersonLifecycle,
    allowed,
    check_denied,
    check_unavailable,
    complete,
)
from nora.infra.sql.engine import reading
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_PERSON
from nora.people.domain.grant_store import GrantStore

log = logging.getLogger("nora.people.managed")
_ANSWER_SECONDS = 5.0


def _what_stands(asked: Collection[EffectiveQuestion]) -> sa.CompoundSelect[tuple[str | None, ...]]:
    """The statements these questions are about, and whoever of their people is suspended."""
    # One statement of SQL, so all of it is of one moment.
    people = sa.bindparam("people", sorted({q.sender.id for q in asked if q.sender is not None}),
                          type_=pg.ARRAY(sa.Text))
    actions = sa.bindparam("actions", sorted({q.action.value for q in asked}),
                           type_=pg.ARRAY(sa.Text))
    places = sorted({(place.kind.value, place.key) for q in asked for place in q.reach})
    place = sa.func.unnest(
        sa.bindparam("kinds", [kind for kind, _ in places], type_=pg.ARRAY(sa.Text)),
        sa.bindparam("keys", [key for _, key in places], type_=pg.ARRAY(sa.Text)),
    ).table_valued(
        sa.column("kind", sa.Text), sa.column("key", sa.Text), name="place").render_derived()
    held, nothing = ACCESS_STATEMENT.c, sa.null().cast(sa.Text)
    return sa.union_all(
        sa.select(held.subject_id, held.action, held.resource_kind, held.resource_key, held.effect)
        .join_from(ACCESS_STATEMENT, place, sa.and_(
            held.resource_kind == place.c.kind, held.resource_key == place.c.key))
        .where(sa.or_(held.subject_id == sa.any_(people), held.subject_id.is_(None)),
               held.action == sa.any_(actions)),
        sa.select(MANAGED_PERSON.c.person_id, nothing, nothing, nothing, nothing)
        .where(MANAGED_PERSON.c.person_id == sa.any_(people),
               MANAGED_PERSON.c.lifecycle == PersonLifecycle.SUSPENDED.value))


class RecordGrantStore(GrantStore):
    """Every `ask` reads anew, so a change is in force with its commit, in every process. The tree
    is the caller's, who sees to it that it did not move meanwhile."""

    def __init__(self, engine: AsyncEngine, *, answer_seconds: float = _ANSWER_SECONDS) -> None:
        self._reads, self._answer_seconds = reading(engine), answer_seconds

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        # What the tree alone denies needs no record, so it is denied without one too.
        effective = [resolve_question(question, registry) for question in questions]
        asked = {one for one in effective if one is not None}
        if not asked:
            return tuple(check_denied() for _ in questions)
        try:
            async with asyncio.timeout(self._answer_seconds), self._reads.connect() as conn:
                rows = (await conn.execute(_what_stands(asked))).all()
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            log.error("access record unread: error=%s", type(exc).__name__)
            return tuple(check_denied() if one is None else check_unavailable("store-failure")
                         for one in effective)
        suspended = {Identity(row.subject_id) for row in rows if row.action is None}
        statements = StatementsByPlace(
            Statement(
                ANYONE if row.subject_id is None else Identity(row.subject_id), Action(row.action),
                ResourceAddress(ResourceKind(row.resource_kind), row.resource_key),
                Effect(row.effect))
            for row in rows if row.action is not None)
        return tuple(
            allowed() if evaluate(
                replace(question, suspended=True) if question.sender in suspended else question,
                statements, registry) is ContractVerdict.ALLOWED
            else check_denied()
            for question in questions)

    async def rebuild(
        self,
        registry: ResourceRegistry,
        statements: Iterable[Statement],
    ) -> Outcome:
        """Nothing to do: what is recorded is what is asked."""
        return complete()


async def suspended_on_record(engine: AsyncEngine) -> dict[str, bool]:
    """Every person on record, and whether they are suspended."""
    person = MANAGED_PERSON.c
    async with reading(engine).connect() as conn:
        rows = (await conn.execute(sa.select(person.person_id, person.lifecycle))).all()
    return {row.person_id: row.lifecycle == PersonLifecycle.SUSPENDED.value for row in rows}
