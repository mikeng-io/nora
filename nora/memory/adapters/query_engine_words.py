"""Rank the rows of a scope by the words of a query: the rarer a word, the more it counts (BM25).

A row counts once for each word it holds, and the longer it is the less. How rare a word is, is
counted only in rows that surely may be told (`surely_told`), so nothing that a reader is not told
can shift a weight, an order or what counts as found.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, array

from nora.domain.acquaintances import LINES
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.graph_words import CALLED_WORDS, TEXT_WORDS, word_key, words_of
from nora.memory.adapters.query_engine_clock import ClockSearch
from nora.memory.domain.retrieval import RetrievalScope

#: The usual values: how much one word may count at most, and how far length damps it.
_MOST, _DAMPED = 1.2, 0.75
#: A word below this part of the weightiest one that is held anywhere is left out: it is in so many
#: rows that it says nothing beside the others, and reading them all is what a search would cost.
_COMMON = 0.25
#: What a row must hold to be found, as a part of the weightiest word asked for. A word that no row
#: holds counts among them, so a question about nothing here finds nothing by "the" and "when".
_FOUND = 0.5
_INACTIVE = ("hidden", "retired", "ended", "superseded", "merged", "tombstoned")


@dataclass(frozen=True, slots=True)
class WordRanks:
    """Each row found, its score, and whether what it is called is what found it."""

    rows: Any
    _rare: Any
    _floor: Any

    def holds(self, text: Any) -> sa.ColumnElement[bool]:
        """Whether a text outside the scope holds enough of the words to be found."""
        held = sa.select(sa.func.sum(self._rare.c.weight)).where(
            self._rare.c.word == sa.any_(words_of(text, singles=True))).scalar_subquery()
        return held >= sa.select(self._floor.c.least).scalar_subquery()


def surely_told(audience: RetrievalScope | None) -> sa.ColumnElement[bool]:
    """Whether a row in the scope passes the check that comes after the search, whatever else is
    known of the readers: it is live and rests on what was said in one room that is open to them,
    or was written in one and names no source."""
    if audience is None:
        return sa.true()
    if (clearance := audience.clearance) is None:
        return sa.false()
    s = GRAPH_SEARCH.c
    said = sa.func.jsonb_build_array(sa.func.jsonb_build_array("message", None, s.lineage_room))
    of_one_room = sa.and_(
        s.lineage_room.in_(sorted(clearance.rooms)),
        sa.or_(s.lineage == said, s.lineage == sa.func.jsonb_build_object("row", said)),
        sa.or_(s.origin_room.is_(None), s.origin_room.in_(sorted(clearance.rooms))))
    unsourced = sa.and_(
        s.lineage.in_((sa.func.jsonb_build_array(), sa.func.jsonb_build_object())),
        s.origin_room.in_(sorted(clearance.rooms)))
    return sa.func.coalesce(sa.and_(
        s.state.not_in(_INACTIVE), sa.or_(of_one_room, unsourced),
        *((s.table_name.not_in(sorted(LINES)),) if clearance.before.lines_unread else ()),
    ), sa.false())


def word_ranks(
    unit: str, query: str, rooms: Collection[str] | None, scope: sa.Select[Any],
    audience: RetrievalScope | None, *,
    clock: ClockSearch | None = None, called: sa.ColumnElement[bool] | None = None,
) -> WordRanks:
    """Rank `scope`, a selection of `graph_search` rows over `clock.joined()` when there is a clock.
    `rooms` are the lineage rooms it may hold, None for any. With `called`, a claim of which that
    holds is also found by its title, attribute and value."""
    s = GRAPH_SEARCH.c
    text = s.text if clock is None else clock.text
    told = _cte(scope.where(text.is_not(None)).with_only_columns(
        s.graph_id, s.lineage_room, sa.func.octet_length(text).label("size"),
        surely_told(audience).label("sure"), maintain_column_froms=True), "word_scope")
    asked = sa.func.unnest(words_of(query, singles=False)).column_valued("word")
    words = _cte(sa.select(asked.label("word")).distinct(), "asked_words")
    room = (sa.select(told.c.lineage_room.label("room")).distinct() if rooms is None else
            sa.select(sa.func.unnest(sa.cast(sorted(rooms), ARRAY(sa.Text))).label("room")))
    rooms_asked = room.subquery("asked_rooms")
    keys = _cte(sa.select(
        words.c.word, word_key(unit, rooms_asked.c.room, words.c.word).label("key"),
    ).select_from(words.join(rooms_asked, sa.true())), "word_keys")
    total = _cte(sa.select(
        sa.func.count().label("rows"), sa.func.avg(told.c.size).label("size"),
    ).where(told.c.sure), "sure_rows")
    # Counted key by key, so that the many rows of a common word are never gathered.
    in_key = _held(keys, told, clock, counting=True).subquery("key_counts")
    counted = sa.select(in_key.c.word, sa.func.sum(in_key.c.rows).label("rows")).group_by(
        in_key.c.word).subquery("sure_counts")
    # A word that no row holds weighs as one that a single row holds: among a few rows nothing
    # tells how rare it is, and it would outweigh every word that is there.
    df = sa.func.greatest(counted.c.rows, 1)
    weight = sa.func.ln(1 + (sa.func.greatest(total.c.rows, 1) - df + 0.5) / (df + 0.5))
    rare = _cte(sa.select(
        words.c.word, weight.label("weight"), counted.c.rows.is_not(None).label("held"),
    ).select_from(
        words.outerjoin(counted, counted.c.word == words.c.word).join(total, sa.true())),
        "word_weights")
    floor = _cte(sa.select(
        (_FOUND * sa.func.max(rare.c.weight)).label("least"),
        sa.func.coalesce(
            _COMMON * sa.func.max(rare.c.weight).filter(rare.c.held), 0).label("noise"),
    ), "word_floor")
    kept = _cte(sa.select(rare.c.word, rare.c.weight).where(
        rare.c.weight >= sa.select(floor.c.noise).scalar_subquery()), "kept_words")
    kept_keys = _cte(sa.select(keys.c.word, keys.c.key).join(
        kept, kept.c.word == keys.c.word), "kept_keys")
    held = _held(kept_keys, told, clock).subquery("kept_held")
    least = sa.select(floor.c.least).scalar_subquery()
    # Without a row to measure by, each row is as long as any.
    length = held.c.size / sa.func.coalesce(
        sa.select(total.c.size).scalar_subquery(), held.c.size, 1)
    in_text = sa.select(
        held.c.graph_id, sa.func.sum(kept.c.weight).label("weight"),
        (sa.func.sum(kept.c.weight) * _damped(sa.func.min(length))).label("score"),
    ).select_from(held.join(kept, kept.c.word == held.c.word)).group_by(held.c.graph_id)
    if called is None:
        found = in_text.having(sa.func.sum(kept.c.weight) >= least).subquery("rows_by_words")
        return WordRanks(sa.select(
            found.c.graph_id, found.c.score, sa.false().label("named"),
        ).cte("word_ranks"), kept, floor)
    by_text = in_text.subquery("rows_by_text")
    by_name = _named(kept_keys, kept, told, called).subquery("rows_by_name")
    either = by_text.outerjoin(by_name, by_name.c.graph_id == by_text.c.graph_id, full=True)
    named = sa.func.coalesce(by_name.c.weight >= least, sa.false())
    return WordRanks(sa.select(
        sa.func.coalesce(by_text.c.graph_id, by_name.c.graph_id).label("graph_id"),
        (sa.func.coalesce(by_text.c.score, 0) + sa.func.coalesce(by_name.c.weight * _damped(0), 0))
        .label("score"), named.label("named"),
    ).select_from(either).where(sa.or_(by_text.c.weight >= least, named)).cte("word_ranks"),
        kept, floor)


def _damped(length: Any) -> Any:
    return (_MOST + 1) / (1 + _MOST * (1 - _DAMPED + _DAMPED * length))


def _held(keys: Any, told: Any, clock: ClockSearch | None, *, counting: bool = False) -> Any:
    """Each word of `keys` with each row that holds it, or with how many surely told rows do."""
    s = GRAPH_SEARCH.c
    holds = TEXT_WORDS.contains(array([keys.c.key]))
    columns = (told.c.graph_id, told.c.size)
    if clock is not None:
        then = clock.rows.c
        holds = sa.and_(holds, s.graph_id.not_in(sa.select(then.graph_id)))
    rows = sa.select(s.graph_id).select_from(GRAPH_SEARCH).where(holds).offset(0)
    if counting:
        here = rows.correlate(keys).subquery("rows_with_word")
        count = sa.select(sa.func.count().label("rows")).select_from(
            here.join(told, told.c.graph_id == here.c.graph_id)).where(told.c.sure).lateral("count")
        now = sa.select(keys.c.word, count.c.rows).select_from(keys.join(count, sa.true()))
    else:
        with_word = rows.lateral("rows_with_word")
        now = sa.select(keys.c.word, *columns).select_from(keys.join(with_word, sa.true()).join(
            told, told.c.graph_id == with_word.c.graph_id))
    if clock is None:
        return now
    # The index holds a row's words of today; one that read otherwise at the clock is cut again.
    word = sa.select(sa.func.unnest(words_of(then.text_at, singles=True)).label("word")).lateral(
        "words_then")
    past = sa.select(word.c.word, *columns, told.c.sure).distinct().select_from(
        clock.rows.join(told, told.c.graph_id == then.graph_id).join(word, sa.true())
        .join(keys, keys.c.word == word.c.word)).subquery("held_then")
    if counting:
        return now.union_all(sa.select(past.c.word, sa.func.count()).where(
            past.c.sure).group_by(past.c.word))
    return now.union_all(sa.select(past.c.word, past.c.graph_id, past.c.size))


def _named(keys: Any, kept: Any, told: Any, called: sa.ColumnElement[bool]) -> sa.Select[Any]:
    c = CLAIM.c
    rows = sa.select(c.id).select_from(CLAIM).where(
        CALLED_WORDS.contains(array([keys.c.key])), called).offset(0).lateral("claims_called")
    return sa.select(told.c.graph_id, sa.func.sum(kept.c.weight).label("weight")).select_from(
        kept.join(keys, keys.c.word == kept.c.word).join(rows, sa.true())
        .join(told, told.c.graph_id == rows.c.id)).group_by(told.c.graph_id)


def _cte(query: Any, name: str) -> Any:
    return query.cte(name).prefix_with("MATERIALIZED", dialect="postgresql")
