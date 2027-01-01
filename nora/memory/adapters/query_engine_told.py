"""What a member is told of a row the holdings read could send: whether it says anything by
itself, and the one it is told as, when it only holds that one.

A conversation of a single message is that message, and a message that is only one picture is
that picture. What was taken back says nothing any more, nor does a count of no
answers. Nothing here decides who sees a row: every row it leads to is admitted like any other.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import SAID
from nora.domain.sent import SENT_MARKER
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_EXCHANGE
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_time_schema import HOLDING_ITEM_TABLES, row_key
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGES, METADATA
from nora.memory.domain.query_engine import GraphRow

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

_WORD = r"\S"
#: The notes of one conversation looked at for its name, newest first.
NOTES = 8


#: A removal says that what was read before no longer stands; a page and a post what they are.
_ALWAYS = frozenset({"message_delete", "fetched_pages", "social_item"})


#: Bound for each question, so that its text is written once for everybody.
_UNIT = sa.bindparam("told_unit", type_=sa.Text)
#: One array, however many keys: a page's line ends reach thousands.
_ASKED = sa.any_(sa.bindparam("told_ids", type_=pg.ARRAY(sa.Text)))


def _stands(
    message_id: sa.ColumnElement[Any], until: datetime | None = None,
) -> sa.ColumnElement[bool]:
    """Whether the message was not taken back, by `until` for a pass of an earlier moment."""
    # Its own removals are found first, and only of them is it asked whether they stand: Postgres
    # takes that question for cheap, and would put it of every removal there is for each message.
    # It is told by the table's name, which a removal is revoked under.
    d = MESSAGE_DELETE.c
    by = () if until is None else (d.ts <= int(until.timestamp() * 1000),)
    own = sa.select(d.id, d.unit, d.graph_id).where(d.message_id == message_id, *by).offset(
        0).correlate_except(MESSAGE_DELETE).subquery(MESSAGE_DELETE.name)
    return ~sa.exists(sa.select(own.c.id).where(graph_visible(own)))


def _newest(edited: Any, own: Any, clock: Any = None) -> sa.ColumnElement[Any]:
    """What a message's latest edit says, or it itself; `clock` (NULL live) is a past moment."""
    e = MESSAGE_EDIT.c
    by = () if clock is None else (sa.or_(
        sa.cast(clock, sa.DateTime(timezone=True)).is_(None),
        sa.func.to_timestamp(e.ts / 1000.0) <= clock),)
    latest = sa.select(edited).where(
        e.message_id == MESSAGES.c.id, graph_visible(MESSAGE_EDIT, unit=MESSAGES.c.unit), *by,
    ).order_by(e.id.desc()).limit(1).correlate(MESSAGES).scalar_subquery()
    return sa.func.coalesce(latest, own)


def _body() -> sa.ColumnElement[str]:
    """What a message is stored as now."""
    return sa.func.coalesce(_newest(MESSAGE_EDIT.c.body, MESSAGES.c.body), "")


def lineage_now(clock: Any = None) -> sa.ColumnElement[Any]:
    """A message's sources: what was said in its room, where it was typed and its newest wording
    is."""
    m, entry = MESSAGES.c, sa.func.jsonb_build_array
    return sa.case(
        (sa.and_(m.lineage == sa.cast(sa.literal("{}"), pg.JSONB), m.typed_words,
                 _newest(MESSAGE_EDIT.c.typed_words, m.typed_words, clock)),
         entry(entry("message", SAID, m.origin_room))), else_=m.lineage)


async def message_words(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...],
) -> dict[str, str | None]:
    """What each of these messages is stored as now; none where its latest edit has other limits
    than it, for that is not applied and the old words do not stand."""
    if not ids:
        return {}
    m, e = MESSAGES.c, MESSAGE_EDIT.c
    applied = sa.and_(_newest(e.exposure, m.exposure) == m.exposure,
                      _newest(e.lineage, m.lineage) == m.lineage)
    return dict((await conn.execute(sa.select(
        m.graph_id, sa.case((applied, _body())),
    ).where(m.unit == unit, m.graph_id.in_(ids)))).tuples().all())


def _worded() -> sa.ColumnElement[bool]:
    """Whether a message has words of its own beside what it was sent with."""
    return sa.func.regexp_replace(_body(), SENT_MARKER, "", "g").regexp_match(_WORD)


def _picture() -> sa.ScalarSelect[str]:
    """The one thing a message without words was sent with, where that is a row of its own."""
    p = METADATA.tables["media_item"].c
    return sa.select(sa.func.min(p.graph_id)).where(
        p.message_id == MESSAGES.c.id, p.unit == MESSAGES.c.unit, p.state == "live",
        ~_worded(), sa.func.regexp_count(_body(), SENT_MARKER) <= 1,
    ).correlate(MESSAGES).scalar_subquery()


def says_something(table: sa.Table) -> sa.ColumnElement[bool]:
    """Whether a row of `table` says something to whoever reads it alone."""
    c = table.c
    if table is MESSAGES:
        # One that only holds a picture is told as that; anything else it was sent with says so.
        return sa.and_(_body().regexp_match(_WORD), _picture().is_(None), _stands(c.id))
    if table is GRAPH_EXCHANGE:
        return sa.func.cardinality(c.members) > 1
    if table is MESSAGE_EDIT:
        # Every edit shows the message as it stands now, so the latest says it for all of them.
        later = MESSAGE_EDIT.alias("later_edit")
        return sa.and_(_stands(c.message_id), ~sa.exists(sa.select(later.c.id).where(
            later.c.message_id == c.message_id, later.c.id > c.id)))
    if table.name == "message_reaction":
        return sa.and_(c.removed == 0, _stands(c.message_id))
    if table.name == "media_item":
        return _stands(c.message_id)
    if table.name == "rollup_response":
        return sa.and_(c.replies + c.reactions > 0, _stands(c.message_id))
    if table.name == "platform_observation":
        return sa.or_(
            sa.and_(c.source_kind == "pin", c.operation.in_(("add", "remove")),
                    c.target_message_id.is_not(None), _stands(c.target_message_id)),
            sa.and_(c.source_kind == "room", c.operation.in_(("create", "revise")),
                    c.payload["fields"]["name"].astext.op("~")(_WORD)))
    if table.name == "platform_object_state":
        return sa.and_(c.source_kind.in_(("poll", "offer")),
                       c.source_state["question"].astext.op("~")(_WORD))
    return sa.true()


@functools.cache
def _alone() -> sa.CompoundSelect[Any]:
    e, m = GRAPH_EXCHANGE.c, MESSAGES.c
    alone = sa.select(e.graph_id, e.members[1]).where(
        e.unit == _UNIT, e.graph_id == _ASKED, e.state == "live",
        sa.func.cardinality(e.members) == 1)
    pictured = sa.select(m.graph_id, _picture()).where(
        m.unit == _UNIT, m.graph_id == _ASKED, _stands(m.id))
    return sa.union_all(alone, pictured)


async def _held_alone(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...],
) -> dict[str, str]:
    found = await conn.execute(_alone(), {_UNIT.key: unit, "told_ids": list(ids)})
    return {key: held for key, held in found if held is not None}


@functools.cache
def _saying_nothing() -> sa.CompoundSelect[Any]:
    tables = [METADATA.tables[name] for name in HOLDING_ITEM_TABLES if name not in _ALWAYS]
    return sa.union_all(*(
        sa.select(row_key(table)).where(
            table.c.unit == _UNIT, row_key(table) == _ASKED,
            sa.not_(sa.func.coalesce(says_something(table), sa.false())))
        for table in tables
    ))


async def _silent(conn: AsyncConnection, unit: str, ids: tuple[str, ...]) -> set[str]:
    return set(await conn.scalars(
        _saying_nothing(), {_UNIT.key: unit, "told_ids": list(ids)}))


async def told_rows(
    session: _MemberSession, rows: Mapping[str, GraphRow],
) -> dict[str, GraphRow]:
    """Each of the admitted `rows` as it is told, by its own id: itself, or the row it only
    holds where the viewer may see that; one that says nothing is missing."""
    of = {key: row for key, row in rows.items()
          if row.kind in ("item", "aggregate") and not row.deleted_source}
    if not of:
        return dict(rows)
    conn, unit = session._conn, session.unit
    once = await _held_alone(conn, unit, tuple(of))
    # The one message of a conversation may itself be no more than its picture.
    twice = await _held_alone(conn, unit, tuple(once.values())) if once else {}
    heads = {key: (held, twice.get(held)) for key, held in once.items()}
    unread = tuple({key for pair in heads.values() for key in pair if key and key not in rows})
    admitted = session._structural_rows(await session._read_structure(unread)) if unread else {}
    seen = {**rows, **admitted}
    told = dict(rows)
    for key, (held, within) in heads.items():
        found = (seen.get(within) if within else None) or seen.get(held)
        if found is not None:
            told[key] = found
    asked = tuple({row.graph_id for row in told.values() if row.kind in ("item", "aggregate")})
    silent = await _silent(conn, unit, asked)
    return {key: row for key, row in told.items() if row.graph_id not in silent}


async def note_edge_ids(
    conn: AsyncConnection, unit: str, targets: tuple[str, ...],
) -> tuple[str, ...]:
    """The lines from the newest live claims that rest on or cite each of `targets`, newest
    first, a few for each."""
    keys = sa.values(sa.column("dst", sa.Text), name="noted").data([(key,) for key in targets])
    e, c = EDGE.c, CLAIM.c
    leading = sa.select(e.id, c.asserted_at).select_from(EDGE.join(
        CLAIM, sa.and_(c.unit == e.unit, c.id == e.src_id),
    )).where(
        e.unit == unit, e.dst_id == keys.c.dst, e.type.in_(("cites", "rests_on")),
        e.state == "live", c.state == "live",
    ).order_by(c.asserted_at.desc(), e.id).limit(NOTES).correlate(keys).lateral()
    return tuple(await conn.scalars(sa.select(leading.c.id).select_from(
        keys.join(leading, sa.true())).order_by(leading.c.asserted_at.desc(), leading.c.id)))
