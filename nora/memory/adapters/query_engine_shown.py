"""The rows of a unit that hold the words of a member's query in what a page shows of them: each
is found by an index, newest first, and admitted whole before it is matched, weighed or counted.

So what is kept back, a row or a word of one, neither finds anything nor takes the place of what is
there (docs/design/cognition/retrieval.md «The walk»)."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    ENTITY,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    INTENTION,
    MEDIA_ITEM,
)
from nora.infra.sql.graph_words import CALLED_WORDS, CLAIM_IS_SHOWN, TEXT_WORDS, words_of
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGE_EDIT, MESSAGES
from nora.infra.sql.schema_social import SOCIAL_ITEM
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.query_engine_search import _event_time, _search_scope
from nora.memory.adapters.query_engine_told import message_words
from nora.memory.adapters.query_engine_walk import (
    FAULTS,
    GIVEN,
    closed_source,
    exposures,
    heads,
    may_be_read,
)
from nora.memory.app.api_reads import in_turns
from nora.memory.domain.query_engine import (
    REVISIONS_UNREAD,
    GraphReadResult,
    GraphRow,
    GraphStop,
    HeldWords,
    ShownWords,
)
from nora.memory.domain.registration import ITEM_SOURCES
from nora.memory.domain.retrieval import RetrievalScope
from nora.memory.domain.word_matches import matches

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_member import _MemberSession

#: How many rows that hold a word, each of them shown, are ranked against each other. Past them only
#: a word that few of them hold is looked for further back.
RANKED_ROWS = 2000
#: How many rows are admitted together, and how many different words of a query are looked up.
_STEP, _LOOKED_UP = 500, 512
#: No row stands in one of these: it gave way, was merged or is hidden.
_INACTIVE = ("hidden", "retired", "superseded", "merged", "tombstoned")

_Place = tuple[datetime, str]


@dataclass(frozen=True, slots=True)
class _Match:
    """A row as it is given, and which of the words asked for its name and all it shows hold."""

    row: GraphRow
    named: frozenset[str]
    every: frozenset[str]


async def by_shown_words(
    session: _MemberSession, words: str, places: int, shown: ShownWords,
) -> GraphReadResult[GraphRow]:
    """The `places` rows that answer `words` best, by what is `shown` of each. Where the time is
    over before all were looked through there is no answer, for nobody knows what was missed."""
    started = monotonic()
    try:
        async with asyncio.timeout_at(session._deadline), session.scanning():
            asked = await _asked(session, words)
            found, whole = await _holding(session, asked, shown)
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except FAULTS as exc:
        return GraphReadResult("unavailable", cause=statement_failure("words", exc, started))
    answers = matches(asked, [(one.named, one.every) for one in found], among=RANKED_ROWS)
    # What was worked out before the records it rests on, and of those that answer alike the newest.
    ranked = sorted(
        (one.row.source in ITEM_SOURCES, not answer[0], -answer[1], at)
        for at, (one, answer) in enumerate(zip(found, answers, strict=True)) if answer is not None)
    best = {(row := found[at].row).graph_id: row for *_, at in ranked}
    return GraphReadResult("ok", tuple(best.values())[:places],
                           None if whole else GraphStop("lexical", "breadth"))


async def _holding(
    session: _MemberSession, asked: tuple[str, ...], shown: ShownWords,
) -> tuple[list[_Match], bool]:
    """The newest rows that show one of the words `asked`, and whether these are all of them."""
    # Each word has its share, which one that is everywhere uses up: a rare one beside it is then
    # still looked for among all there is. Only what is shown counts, so nothing else ends a search.
    share = RANKED_ROWS // max(1, len(asked)) or 1
    found, counts, left, after, whole = list[_Match](), Counter[str](), asked, None, True
    while left:
        async with aclosing(_steps(session, left, after)) as steps:
            async for step in steps:
                after = step[-1]
                for one in await _shown(session, tuple(key for _, key in step), asked, shown):
                    if len(found) < RANKED_ROWS or any(counts[word] < share for word in one.every):
                        found.append(one)
                        counts.update(one.every)
                    else:
                        whole = False
                rare = tuple(word for word in left if counts[word] < share)
                if not whole and rare != left:
                    left = rare
                    break
            else:
                break
    return found, whole


async def _steps(
    session: _MemberSession, words: tuple[str, ...], after: _Place | None,
) -> AsyncGenerator[list[_Place], None]:
    """The rows the index has under any of `words`, newest first and a step at a time."""
    s, c, at = GRAPH_SEARCH.c, CLAIM.c, _event_time()
    clearance = session.scope.clearance
    scope = RetrievalScope(
        session.unit, "", False, frozenset(), frozenset(), None, {}, clearance=clearance)
    rooms = sa.func.unnest(sa.cast(
        sorted({"", *clearance.rooms, *clearance.told}), ARRAY(sa.Text))).column_valued("room")
    keys = sa.select(sa.func.array_agg(sa.column("key"))).select_from(
        sa.select(sa.func.unnest(sa.func.nora_graph_word_keys(
            session.unit, rooms, sa.cast(words, ARRAY(sa.Text)))).label("key")).subquery(
                "asked_keys")).scalar_subquery()
    holds = sa.select(s.graph_id).where(TEXT_WORDS.overlap(keys)).union(
        sa.select(c.id).where(c.unit == session.unit, CALLED_WORDS.overlap(keys), CLAIM_IS_SHOWN)
    ).subquery("holds_a_word")
    statement = sa.select(at.label("at"), s.graph_id, s.table_name).where(
        s.graph_id.in_(sa.select(holds.c.graph_id)), *_search_scope(
            session.unit, session._time, scope), s.state.not_in(_INACTIVE), *_searchable(session))
    if after is not None:
        statement = statement.where(at <= after[0], sa.or_(at < after[0], s.graph_id > after[1]))
    await session.begin_scan()
    async with session._conn.stream(statement.order_by(at.desc(), s.graph_id)) as rows:
        async for page in rows.partitions(_STEP):
            session.know_tables({key: table for _, key, table in page})
            yield [(when, key) for when, key, _ in page]
            await session.begin_scan()


def _searchable(session: _MemberSession) -> tuple[sa.ColumnElement[bool], ...]:
    """What the index itself can tell of the limits of a page, so that fewer rows are admitted."""
    s, c, t = GRAPH_SEARCH.c, CLAIM.c, ENTITY.c
    claim = sa.exists(sa.select(c.id).where(
        c.unit == s.unit, c.id == s.graph_id, may_be_read(session)))
    thing = sa.exists(sa.select(t.id).where(
        t.unit == s.unit, t.id == s.graph_id, t.pointer_kind.is_(None)))
    ended = (sa.or_(s.table_name != "intention", s.state == "open"),)
    return (s.exposure.in_(exposures(session)), s.table_name.in_(sorted(GIVEN)),
            ~closed_source(session, s.lineage),
            sa.or_(s.table_name != "claim", claim), sa.or_(s.table_name != "entity", thing),
            *(ended if session.scope.outside else ()))


async def _shown(
    session: _MemberSession, ids: tuple[str, ...], asked: tuple[str, ...], shown: ShownWords,
) -> list[_Match]:
    """Those of `ids` the member is given that show a word `asked`, in their order."""
    rows, cut = await heads(session, ids)
    if cut:
        raise GraphReadError(REVISIONS_UNREAD)
    # What a row says now is under the id of its current version, so an older one finds nothing.
    texts = await _texts(session, tuple(key for key, row in rows.items() if (
        row.kind not in ("claim", "intention", "entity") or row.graph_id == key)), shown)
    words = await _cut(session, [
        text for held in texts.values() for text in (held.called, f"{held.text}\n{held.called}")],
        asked)
    pairs = zip(words[::2], words[1::2], strict=True)
    return [_Match(rows[key], *pair) for key, pair in zip(texts, pairs, strict=True) if pair[1]]


async def _texts(
    session: _MemberSession, ids: tuple[str, ...], shown: ShownWords,
) -> dict[str, HeldWords]:
    """What is shown of each of `ids` that shows any words."""
    s, c, x, m, e = GRAPH_SEARCH.c, CLAIM.c, GRAPH_EXCHANGE.c, MESSAGES.c, MESSAGE_EDIT.c
    called = sa.func.concat_ws(" ", c.title, sa.func.nullif(c.attribute, "other"), c.value)
    # An edit with other limits than its message's is not applied, and the message has no words.
    unsaid = sa.select(sa.func.array_agg(m.graph_id)).select_from(
        MESSAGE_EDIT.join(MESSAGES, m.id == e.message_id)).where(
        m.unit == session.unit, m.graph_id.is_not(None),
        sa.or_(e.exposure != m.exposure, e.lineage != m.lineage)).scalar_subquery()
    found = {row.graph_id: row for row in await session._conn.execute(sa.select(
        s.graph_id, s.table_name, _told_text().label("text"), s.origin_room,
        called.label("called"), x.members,
        sa.func.coalesce(x.members.overlap(unsaid), sa.false()).label("unsaid"),
    ).select_from(
        GRAPH_SEARCH.outerjoin(CLAIM, sa.and_(c.unit == s.unit, c.id == s.graph_id)).outerjoin(
            GRAPH_EXCHANGE, sa.and_(x.unit == s.unit, x.graph_id == s.graph_id)),
    ).where(s.unit == session.unit, s.text.is_not(None), s.graph_id.in_(ids)))}
    held = {key: HeldWords(row.table_name, row.text, row.called, row.origin_room)
            for key in ids if (row := found.get(key)) is not None and row.text}
    given = dict(zip(held, await in_turns(held.values(), shown), strict=True))
    # Only a talk that is cut, or holds something to keep back, is looked at message by message.
    closer = [key for key, one in held.items() if one.source == "graph_exchange" and (
        found[key].unsaid or given[key] != one)]
    said = await message_words(session._conn, session.unit, tuple(dict.fromkeys(
        member for key in closer for member in found[key].members)))
    for key in closer:
        given[key] = shown(replace(
            held[key], said=tuple(said.get(one) for one in found[key].members)))
    return {key: one for key, one in given.items() if one is not None}


def _told_text() -> sa.ColumnElement[Any]:
    """Of what the index holds of a row the part that an answer shows."""
    # No finish condition of an intention, no other name of a thing and no title of a picture.
    s, n, t, i, p, o = (table.c for table in (
        GRAPH_SEARCH, INTENTION, ENTITY, SOCIAL_ITEM, MEDIA_ITEM, MEDIA_OBJECTS))
    parts = {
        "intention": sa.select(n.content).where(n.unit == s.unit, n.id == s.graph_id),
        "entity": sa.select(t.name).where(t.unit == s.unit, t.id == s.graph_id),
        "social_item": sa.select(sa.func.coalesce(
            sa.func.nullif(sa.func.btrim(i.caption), ""), i.alt_text)).where(
            i.unit == s.unit, i.graph_id == s.graph_id),
        "media_item": sa.select(o.description).select_from(
            MEDIA_ITEM.join(MEDIA_OBJECTS, o.sha256 == p.sha256)).where(
            p.unit == s.unit, p.graph_id == s.graph_id),
    }
    return sa.case(*((s.table_name == table, part.correlate(GRAPH_SEARCH).scalar_subquery())
                     for table, part in parts.items()), else_=s.text)


async def _asked(session: _MemberSession, words: str) -> tuple[str, ...]:
    await session.begin_scan()
    cut = await session._conn.scalar(sa.select(words_of(words, singles=False)))
    return tuple(dict.fromkeys(cut or ()))[:_LOOKED_UP]


async def _cut(
    session: _MemberSession, texts: list[str], asked: tuple[str, ...],
) -> list[frozenset[str]]:
    """Which of the words `asked` each of `texts` holds."""
    if not texts:
        return []
    given = sa.func.unnest(sa.cast(texts, ARRAY(sa.Text))).table_valued(
        "text", with_ordinality="place").render_derived(name="given")
    word = sa.func.unnest(words_of(given.c.text, singles=True)).column_valued("word")
    held = sa.select(sa.func.array_agg(word.distinct())).where(
        word == sa.any_(sa.cast(asked, ARRAY(sa.Text)))).correlate(given).scalar_subquery()
    return [frozenset(row or ()) for row in await session._conn.scalars(
        sa.select(held).select_from(given).order_by(given.c.place))]
