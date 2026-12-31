"""`GrantStore` over Nora's own record: the access contract, asked over the statements and
suspensions of one moment. It keeps no answer. What is published to another store is that one's."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable, Sequence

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
    judge,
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
from nora.infra.sql.engine import DRIVER_FAULTS, reading
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_ALIAS, MANAGED_PERSON
from nora.people.app.access_comparison import Everybody
from nora.people.domain.grant_store import GrantStore

log = logging.getLogger("nora.people.managed")
_ANSWER_SECONDS = 5.0
#: No answer from the database, or a row that the contract cannot read.
_UNREAD: tuple[type[Exception], ...] = (
    SQLAlchemyError, *DRIVER_FAULTS, OSError, TimeoutError, ValueError)


def _what_stands(asked: Collection[EffectiveQuestion]) -> sa.CompoundSelect[tuple[str | None, ...]]:
    """Under each id asked about: its statements, and a row without an action if it is suspended."""
    # One statement of SQL, so all of it is of one moment, who somebody is now included. A link
    # retires an id first and moves its statements after that: until then they are the survivor's.
    people = sa.func.unnest(sa.bindparam(
        "people", sorted({q.sender.id for q in asked if q.sender is not None}),
        type_=pg.ARRAY(sa.Text))).table_valued(
            sa.column("id", sa.Text), name="people").render_derived()
    alias, former = MANAGED_ALIAS.alias("alias").c, MANAGED_ALIAS.alias("former").c
    named = sa.select(
        people.c.id.label("asked"), sa.func.coalesce(alias.person_id, people.c.id).label("now"),
    ).join_from(people, alias.person_id.table, alias.former_person_id == people.c.id,
                isouter=True).cte("named")
    known = sa.union_all(
        sa.select(named.c.asked, named.c.now.label("held")),
        sa.select(named.c.asked, former.former_person_id)
        .join_from(named, former.person_id.table, former.person_id == named.c.now)).cte("known")
    places = sorted({(place.kind.value, place.key) for q in asked for place in q.reach})
    place = sa.func.unnest(
        sa.bindparam("kinds", [kind for kind, _ in places], type_=pg.ARRAY(sa.Text)),
        sa.bindparam("keys", [key for _, key in places], type_=pg.ARRAY(sa.Text)),
    ).table_valued(
        sa.column("kind", sa.Text), sa.column("key", sa.Text), name="place").render_derived()
    held, nothing = ACCESS_STATEMENT.c, sa.null().cast(sa.Text)
    there = sa.and_(held.resource_kind == place.c.kind, held.resource_key == place.c.key)
    about = held.action == sa.any_(sa.bindparam(
        "actions", sorted({q.action.value for q in asked}), type_=pg.ARRAY(sa.Text)))
    what = held.action, held.resource_kind, held.resource_key, held.effect
    return sa.union_all(
        sa.select(known.c.asked, *what)
        .join_from(known, ACCESS_STATEMENT, held.subject_id == known.c.held)
        .join(place, there).where(about),
        sa.select(nothing, *what).join_from(ACCESS_STATEMENT, place, there)
        .where(held.subject_id.is_(None), about),
        sa.select(named.c.asked, nothing, nothing, nothing, nothing)
        .join_from(named, MANAGED_PERSON, MANAGED_PERSON.c.person_id == named.c.now)
        # Not «suspended»: a state that this version does not know opens nothing.
        .where(MANAGED_PERSON.c.lifecycle != PersonLifecycle.ACTIVE.value))


def _statement(row: sa.Row[tuple[str | None, ...]]) -> Statement:
    return Statement(
        ANYONE if row.asked is None else Identity(row.asked), Action(row.action),
        ResourceAddress(ResourceKind(row.resource_kind), row.resource_key), Effect(row.effect))


class RecordGrantStore(GrantStore):
    """Every `ask` reads anew, so a change is in force with its commit, in every process. The tree
    is the caller's, who sees to it that it did not move meanwhile."""

    def __init__(
        self, engine: AsyncEngine, *, publishes_to: GrantStore | None = None,
        answer_seconds: float = _ANSWER_SECONDS,
    ) -> None:
        """`publishes_to` is kept for a release that still asks it, and is never asked here."""
        self._reads, self._answer_seconds = reading(engine), answer_seconds
        self._published = publishes_to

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
            suspended = {Identity(row.asked) for row in rows if row.action is None}
            statements = StatementsByPlace(
                _statement(row) for row in rows if row.action is not None)
        except _UNREAD as exc:
            # A row the contract cannot read may be a deny, so nobody it is about gets an answer.
            log.error("access record unread: error=%s", type(exc).__name__)
            return tuple(check_denied() if one is None else check_unavailable("store-failure")
                         for one in effective)
        return tuple(
            allowed() if one is not None and one.sender not in suspended
            and judge(one, statements) is ContractVerdict.ALLOWED
            else check_denied()
            for one in effective)

    async def rebuild(
        self,
        registry: ResourceRegistry,
        statements: Iterable[Statement],
    ) -> Outcome:
        if self._published is None:
            return complete()  # what is recorded is what is asked
        return await self._published.rebuild(registry, statements)


async def everybody_on_record(engine: AsyncEngine) -> Everybody:
    """Every person on record with whether they are suspended, and every id that is retired."""
    person, nothing = MANAGED_PERSON.c, sa.null().cast(sa.Text)
    async with reading(engine).connect() as conn:
        rows = (await conn.execute(sa.union_all(
            sa.select(person.person_id, person.lifecycle),
            sa.select(MANAGED_ALIAS.c.former_person_id, nothing)))).all()
    return Everybody(
        {row.person_id: row.lifecycle != PersonLifecycle.ACTIVE.value
         for row in rows if row.lifecycle is not None},
        frozenset(row.person_id for row in rows if row.lifecycle is None))
