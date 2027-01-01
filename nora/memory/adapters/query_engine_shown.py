"""What a member's search may find a row by: its words as a page shows them, never as they are
stored. What a match, an order or a weight told of the stored words would give back a coordinate
that is masked or a text that is withheld (docs/design/cognition/retrieval.md «The walk»)."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import replace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_EXCHANGE, GRAPH_SEARCH
from nora.infra.sql.graph_words import CALLED_WORDS, CLAIM_IS_SHOWN, TEXT_WORDS
from nora.infra.sql.schema import MESSAGE_EDIT, MESSAGES
from nora.memory.adapters.query_engine_clock import ClockSearch
from nora.memory.adapters.query_engine_told import message_words
from nora.memory.adapters.query_engine_words import asked_keys
from nora.memory.app.api_reads import in_turns
from nora.memory.domain.query_engine import HeldWords, ShownWords


async def reading_otherwise(
    conn: Any, unit: str, rooms: Collection[str], query: str, scope: sa.CTE, shown: ShownWords, *,
    titles: bool,
) -> ClockSearch:
    """The rows of `scope`, and the talks words are weighed in, that hold a word of `query` and are
    not shown as they are stored: each with the words it is shown with, or none. What a claim is
    called is among them where `titles` are searched."""
    s, c = GRAPH_SEARCH.c, CLAIM.c
    keys = asked_keys(unit, query, rooms)
    called = sa.select(c.id).where(
        c.unit == unit, CALLED_WORDS.overlap(keys), CLAIM_IS_SHOWN, sa.true() if titles else
        sa.false())
    holds = sa.select(s.graph_id).where(TEXT_WORDS.overlap(keys)).union(called).subquery(
        "holds_a_word")
    searched = sa.select(sa.func.unnest(scope.c.sample_ids)).scalar_subquery()
    given = {key: (held, now) for key, held, now in await _read(conn, unit, sa.and_(
        s.graph_id.in_(sa.select(holds.c.graph_id)),
        sa.or_(s.table_name == "graph_exchange", s.graph_id.in_(searched))), shown, titles=titles)}
    other = {key: now for key, (held, now) in given.items() if now != held}
    texts = [None if now is None else "\n".join(filter(None, (now.text, now.called)))
             for now in other.values()]
    rows = sa.func.unnest(
        sa.cast([*other], ARRAY(sa.Text)), sa.cast(texts, ARRAY(sa.Text)),
    ).table_valued("graph_id", "text_at").render_derived(name="shown_rows")
    return ClockSearch(sa.select(rows.c.graph_id, rows.c.text_at).cte(
        "shown_otherwise").prefix_with("MATERIALIZED", dialect="postgresql"))


async def shown_as_stored(
    conn: Any, unit: str, ids: tuple[str, ...], shown: ShownWords,
) -> frozenset[str]:
    """Those of `ids` whose every word is shown, so that a vector of them tells nothing else."""
    s = GRAPH_SEARCH.c
    return frozenset(key for key, held, now in await _read(
        conn, unit, s.graph_id.in_(ids), shown, titles=False) if now == held)


async def _read(
    conn: Any, unit: str, which: sa.ColumnElement[bool], shown: ShownWords, *, titles: bool,
) -> Iterable[tuple[str, HeldWords, HeldWords | None]]:
    s, c, x, m, e = GRAPH_SEARCH.c, CLAIM.c, GRAPH_EXCHANGE.c, MESSAGES.c, MESSAGE_EDIT.c
    called = sa.func.concat_ws(" ", c.title, sa.func.nullif(c.attribute, "other"), c.value)
    # An edit with other limits than its message's is not applied, and the message has no words.
    unsaid = sa.select(sa.func.array_agg(m.graph_id)).select_from(
        MESSAGE_EDIT.join(MESSAGES, m.id == e.message_id)).where(
        m.unit == unit, m.graph_id.is_not(None),
        sa.or_(e.exposure != m.exposure, e.lineage != m.lineage)).scalar_subquery()
    found = (await conn.execute(sa.select(
        s.graph_id, s.table_name, s.text, s.origin_room, called.label("called"), x.members,
        sa.func.coalesce(x.members.overlap(unsaid), sa.false()).label("unsaid"),
    ).select_from(
        GRAPH_SEARCH.outerjoin(CLAIM, sa.and_(c.unit == s.unit, c.id == s.graph_id)).outerjoin(
            GRAPH_EXCHANGE, sa.and_(x.unit == s.unit, x.graph_id == s.graph_id)),
    ).where(s.unit == unit, s.text.is_not(None), which))).all()
    held = {row.graph_id: HeldWords(
        row.table_name, row.text, row.called if titles else "", row.origin_room)
        for row in found}
    # Only a talk that is cut, or holds something to keep back, is looked at message by message.
    talks = {row.graph_id: tuple(row.members or ()) for row in found
             if row.table_name == "graph_exchange"}
    first = dict(zip(held, await in_turns(held.values(), shown), strict=True))
    closer = {row.graph_id for row in found if row.graph_id in talks and (
        row.unsaid or first[row.graph_id] != held[row.graph_id])}
    said = await message_words(conn, unit, tuple(dict.fromkeys(
        key for talk in closer for key in talks[talk])))
    for key in closer:
        first[key] = shown(replace(held[key], said=tuple(said.get(one) for one in talks[key])))
    return [(key, one, first[key]) for key, one in held.items()]
