"""The statements standing on one resource, each with the identity its subject now is, and the
people who hold one or are members there."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_ACCOUNT,
    MANAGED_ALIAS,
    MANAGED_IDENTIFIER,
    MANAGED_MEMBERSHIP,
    MANAGED_MEMBERSHIP_SUPPORT,
    MANAGED_PERSON,
)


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


@dataclass(frozen=True)
class Place:
    """One resource of a subjects read and the actions read there."""

    kind: str
    key: str
    actions: tuple[str, ...]


@dataclass(frozen=True)
class SubjectsWhere:
    """`person` is a holder id, `""` for *anyone*, None for all; `text` is matched literally."""

    places: tuple[Place, ...]
    person: str | None = None
    text: str | None = None


@dataclass(frozen=True)
class SubjectRow:
    holder: str | None
    name: str
    statements: int


@dataclass(frozen=True)
class PlacedRow:
    kind: str
    key: str
    row: StatementRow


_STMT = ACCESS_STATEMENT
_OWN = MANAGED_PERSON.alias("own")
_NAMED = MANAGED_PERSON.alias("named")
# An alias points at a live row, one hop, as `_canonical_person` folds it.
_HOLDER = sa.case(
    (_OWN.c.person_id.is_not(None), _STMT.c.subject_id),
    else_=sa.func.coalesce(MANAGED_ALIAS.c.person_id, _STMT.c.subject_id),
)
_NAME = sa.func.coalesce(_NAMED.c.display_name, "")
_FROM = (
    _STMT.outerjoin(_OWN, _OWN.c.person_id == _STMT.c.subject_id)
    .outerjoin(MANAGED_ALIAS, MANAGED_ALIAS.c.former_person_id == _STMT.c.subject_id)
    .outerjoin(_NAMED, _NAMED.c.person_id == _HOLDER)
)


def _place(holder: sa.ColumnElement[str], name: sa.ColumnElement[str]) -> sa.Tuple:
    """`subject_place` in SQL: *anyone*, named, nameless; then the name case ignored, the id."""
    rank = sa.case((holder.is_(None), 0), (name == "", 2), else_=1)
    return sa.tuple_(
        rank, sa.collate(sa.func.lower(name), "C"),
        sa.collate(sa.func.coalesce(holder, ""), "C"),
    )


async def statements_on(engine: AsyncEngine, kind: str, key: str) -> tuple[StatementRow, ...]:
    """One filtered query: no row of another resource is read into the process."""
    query = (
        sa.select(
            _STMT.c.subject_id, _HOLDER.label("holder"), _NAME.label("name"),
            _STMT.c.action, _STMT.c.effect, _STMT.c.source, _STMT.c.created_at,
        )
        .select_from(_FROM)
        .where(_STMT.c.resource_kind == kind, _STMT.c.resource_key == key)
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    return tuple(
        StatementRow(r.subject_id, r.holder, r.name, r.action, r.effect, r.source, r.created_at)
        for r in rows
    )


def placed(
    places: tuple[Place, ...], kind: sa.ColumnElement[str], key: sa.ColumnElement[str],
    action: sa.ColumnElement[str],
) -> sa.ColumnElement[bool]:
    """Whether a row's own columns name one of `places` and an action read there."""
    triples = [(p.kind, p.key, act) for p in places for act in p.actions]
    scope = sa.select(
        sa.func.unnest(
            sa.literal([t[0] for t in triples], ARRAY(sa.Text)),
            sa.literal([t[1] for t in triples], ARRAY(sa.Text)),
            sa.literal([t[2] for t in triples], ARRAY(sa.Text)),
        ).table_valued("kind", "key", "action").render_derived()
    ).subquery("scope")
    return sa.tuple_(kind, key, action).in_(sa.select(scope.c.kind, scope.c.key, scope.c.action))


def _named(asked: SubjectsWhere) -> list[sa.ColumnElement[bool]]:
    """The rows `asked` names: its places with their actions, then its person and its text."""
    where: list[sa.ColumnElement[bool]] = [
        placed(asked.places, _STMT.c.resource_kind, _STMT.c.resource_key, _STMT.c.action)]
    if asked.person == "":
        where.append(_STMT.c.subject_id.is_(None))
    elif asked.person is not None:
        where.append(_HOLDER.in_([asked.person]))
    if asked.text is not None:
        # strpos takes every character as itself: `%` and `_` mean nothing more.
        where.append(sa.func.strpos(sa.func.lower(_NAME), sa.func.lower(asked.text)) > 0)
    return where


async def subjects_within(
    engine: AsyncEngine, asked: SubjectsWhere, *, after: str | None, limit: int,
) -> tuple[SubjectRow, ...] | None:
    """One query: the holders in order past `after` (a holder id, `""` for *anyone*), each
    with the number of statements they hold; the filter, the order and the limit in SQL.
    None when `after` holds nothing `asked` names: a place is only ever one of its own."""
    # One row per statement: its several sources and a merged subject's rows fold here.
    held = (
        sa.select(
            _HOLDER.label("holder"), _NAME.label("name"), _STMT.c.resource_kind,
            _STMT.c.resource_key, _STMT.c.action, _STMT.c.effect,
        )
        .select_from(_FROM).where(*_named(asked)).distinct().subquery("held")
    )
    rank, lname, hid = _place(held.c.holder, held.c.name).clauses
    grouped = (
        sa.select(
            held.c.holder, held.c.name, sa.func.count().label("statements"),
            rank.label("rank"), lname.label("lname"), hid.label("hid"),
        )
        .group_by(held.c.holder, held.c.name).cte("grouped")
    )
    place = sa.tuple_(grouped.c.rank, grouped.c.lname, grouped.c.hid)
    query = sa.select(grouped.c.holder, grouped.c.name, grouped.c.statements)
    if after is not None:
        # The holder itself comes first, at its own place: a cursor naming anyone else
        # finds no row to stand on, and nothing of where that one would sort.
        mark = sa.select(grouped.c.rank, grouped.c.lname, grouped.c.hid).where(
            grouped.c.hid == sa.collate(sa.literal(after), "C")).cte("mark")
        query = query.join(mark, place >= sa.tuple_(mark.c.rank, mark.c.lname, mark.c.hid))
        limit += 1
    query = query.order_by(grouped.c.rank, grouped.c.lname, grouped.c.hid).limit(limit)
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    found = [SubjectRow(r.holder, r.name, r.statements) for r in rows]
    if after is not None:
        if not found or (found[0].holder or "") != after:
            return None
        found = found[1:]
    return tuple(found)


async def statements_of(
    engine: AsyncEngine, asked: SubjectsWhere, holders: tuple[str | None, ...],
) -> tuple[PlacedRow, ...]:
    """One query: every row `asked` names held by one of `holders` (None for *anyone*)."""
    ids = [holder for holder in holders if holder is not None]
    # The subject ids a holder's rows can carry, its own and those merged into it: the
    # statement table's unique index leads with the subject, so only their rows are read.
    carried = sa.union(
        sa.select(sa.func.unnest(sa.literal(ids, ARRAY(sa.Text)))),
        sa.select(MANAGED_ALIAS.c.former_person_id).where(MANAGED_ALIAS.c.person_id.in_(ids)),
    )
    among = [sa.and_(_STMT.c.subject_id.in_(carried), _HOLDER.in_(ids))] if ids else []
    if None in holders:
        among.append(_STMT.c.subject_id.is_(None))
    if not among:
        return ()
    query = (
        sa.select(
            _STMT.c.resource_kind, _STMT.c.resource_key, _STMT.c.subject_id,
            _HOLDER.label("holder"), _NAME.label("name"), _STMT.c.action, _STMT.c.effect,
            _STMT.c.source, _STMT.c.created_at,
        )
        .select_from(_FROM).where(*_named(asked), sa.or_(*among))
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(query)).all()
    return tuple(
        PlacedRow(r.resource_kind, r.resource_key, StatementRow(
            r.subject_id, r.holder, r.name, r.action, r.effect, r.source, r.created_at))
        for r in rows
    )


@dataclass(frozen=True)
class PersonRow:
    """`seen` holds (scope kind, scope id, source) of each membership in the asked scopes, and
    `identifiers` (account id, platform, label, identifier kind, value) of each bound account."""

    person_id: str
    name: str
    lifecycle: str
    seen: tuple[tuple[str, str, str], ...]
    identifiers: tuple[tuple[str, str, str | None, str, str], ...]


def _member_in(scopes: tuple[tuple[str, str], ...]) -> sa.ColumnElement[bool]:
    """The current members of one of `scopes`, each a kind and an id."""
    asked = sa.select(
        sa.func.unnest(
            sa.literal([kind for kind, _ in scopes], ARRAY(sa.Text)),
            sa.literal([scope_id for _, scope_id in scopes], ARRAY(sa.Text)),
        ).table_valued("kind", "id").render_derived()
    ).subquery("asked_scope")
    member = MANAGED_MEMBERSHIP.c
    return sa.and_(member.state == "member", sa.tuple_(member.scope_kind, member.scope_id).in_(
        sa.select(asked.c.kind, asked.c.id)))


async def people_within(
    engine: AsyncEngine, scopes: tuple[tuple[str, str], ...], asked: SubjectsWhere, *,
    after: str | None, limit: int,
) -> tuple[PersonRow, ...] | None:
    """The people on record who are members of `scopes` or hold a statement `asked` names, in
    the order of subjects past `after`; None when `after` is not one of them. The people come
    from one query, and their memberships and accounts from one more each."""
    named = SubjectsWhere(places=asked.places)
    ids = sa.union(
        sa.select(MANAGED_MEMBERSHIP.c.person_id.label("person_id")).where(_member_in(scopes)),
        sa.select(_HOLDER.label("person_id")).select_from(_FROM).where(
            *_named(named), _STMT.c.subject_id.is_not(None)),
    ).subquery("within")
    person = MANAGED_PERSON
    rank, lname, pid = _place(person.c.person_id, person.c.display_name).clauses
    found = sa.select(
        person.c.person_id, person.c.display_name, person.c.lifecycle,
        rank.label("rank"), lname.label("lname"), pid.label("pid"),
    ).where(person.c.person_id.in_(sa.select(ids.c.person_id)))
    if asked.text is not None:
        found = found.where(
            sa.func.strpos(sa.func.lower(person.c.display_name), sa.func.lower(asked.text)) > 0)
    known = found.cte("known")
    place = sa.tuple_(known.c.rank, known.c.lname, known.c.pid)
    query = sa.select(known.c.person_id, known.c.display_name, known.c.lifecycle)
    if after is not None:
        # As for subjects: the cursor's own person comes first, or it names nobody found here.
        # Unless kept, the place would be looked for again for each person it is compared with.
        mark = sa.select(known.c.rank, known.c.lname, known.c.pid).where(
            known.c.pid == sa.collate(sa.literal(after), "C")
        ).cte("mark").prefix_with("MATERIALIZED")
        query = query.join(mark, place >= sa.tuple_(mark.c.rank, mark.c.lname, mark.c.pid))
        limit += 1
    query = query.order_by(known.c.rank, known.c.lname, known.c.pid).limit(limit)
    support, account, ident = MANAGED_MEMBERSHIP_SUPPORT, MANAGED_ACCOUNT, MANAGED_IDENTIFIER
    async with engine.connect() as conn:
        people = (await conn.execute(query)).all()
        if after is not None:
            if not people or people[0].person_id != after:
                return None
            people = people[1:]
        page = [row.person_id for row in people]
        member = MANAGED_MEMBERSHIP
        standing = (await conn.execute(
            sa.select(member.c.person_id, member.c.scope_kind, member.c.scope_id, sa.func.coalesce(
                support.c.source, member.c.source).label("source"))
            .select_from(member.outerjoin(support, sa.and_(
                support.c.person_id == member.c.person_id,
                support.c.scope_kind == member.c.scope_kind,
                support.c.scope_id == member.c.scope_id)))
            .where(member.c.person_id.in_(page), _member_in(scopes))
        )).all()
        bound = (await conn.execute(
            sa.select(
                account.c.person_id, sa.cast(account.c.account_id, sa.Text).label("account_id"),
                account.c.platform, account.c.label, ident.c.kind, ident.c.value)
            .select_from(account.join(ident, ident.c.account_id == account.c.account_id))
            .where(account.c.state == "bound", account.c.person_id.in_(page))
        )).all()
    seen: dict[str, list[tuple[str, str, str]]] = {}
    for r in standing:
        seen.setdefault(r.person_id, []).append((r.scope_kind, r.scope_id, r.source))
    held: dict[str, list[tuple[str, str, str | None, str, str]]] = {}
    for r in bound:
        held.setdefault(r.person_id, []).append(
            (r.account_id, r.platform, r.label, r.kind, r.value))
    return tuple(
        PersonRow(r.person_id, r.display_name, r.lifecycle, tuple(seen.get(r.person_id, ())),
                  tuple(held.get(r.person_id, ())))
        for r in people
    )
