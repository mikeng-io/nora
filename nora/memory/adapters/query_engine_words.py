"""Rank the rows of a scope by the words of a query: the rarer a word, the more it counts (BM25).

A row counts once for each word it holds, and the longer it is the less. How rare a word is, and how
long a row usually is, is counted in talks alone, of which it is settled before the search that the
readers may be told them. So nothing that is kept back shifts a weight, an order or what is found.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, array

from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.graph_words import CALLED_WORDS, CLAIM_IS_SHOWN, TEXT_WORDS, word_key, words_of
from nora.memory.adapters.query_engine_clock import ClockSearch

#: The usual values: how much one word may count at most, and how far length damps it.
_MOST, _DAMPED = 1.2, 0.75
#: A word below this part of the weightiest one that was said is left out: it is in so many talks
#: that it says nothing beside the others.
_COMMON = 0.25
#: What a row must hold to be found, as a part of the weightiest word asked for that was said. One
#: that nobody said only adds to a score: cutting a text without spaces makes such words.
_FOUND = 0.5
#: How many different words of a query are looked up, in the order they come, and how many of those
#: that were ever said are then asked for, the rarest.
_LOOKED_UP, _ASKED = 512, 128


@dataclass(frozen=True, slots=True)
class WordRanks:
    """Each row found, its score, and whether what it is called is what found it."""

    rows: Any
    _asked: Any
    _least: Any

    def holds(self, text: Any) -> sa.ColumnElement[bool]:
        """Whether a text outside the scope holds enough of the words to be found."""
        held = sa.select(sa.func.sum(self._asked.c.weight)).where(
            self._asked.c.word == sa.any_(words_of(text, singles=True))).scalar_subquery()
        return held >= self._least


def word_ranks(
    unit: str, query: str, scope: sa.Select[Any], talks: sa.Select[Any], *,
    clock: ClockSearch | None = None, called: sa.ColumnElement[bool] | None = None,
    weighed_as_read: bool = False,
) -> WordRanks:
    """Rank `scope`, a selection of `graph_search` rows over `clock.joined()` when there is a clock,
    by how rare the words are in `talks`. With `called`, a claim of which that holds is also found
    by its title, attribute and value. With `weighed_as_read`, `talks` too say what `clock` has."""
    s = GRAPH_SEARCH.c
    text = s.text if clock is None else clock.text
    told = _cte(scope.where(text.is_not(None)).with_only_columns(
        s.graph_id, s.lineage_room, sa.func.octet_length(text).label("size"),
        maintain_column_froms=True), "word_scope")
    talk = _cte(talks, "word_talks")
    words = _looked_up(query)
    keys = _keys(unit, words, told, talk)
    asked, least = _weighed(words, keys, talk, clock if weighed_as_read else None)
    asked_keys = _cte(sa.select(asked.c.word, asked.c.weight, keys.c.key).join(
        keys, keys.c.word == asked.c.word), "asked_keys")
    held = _held(asked_keys, told, clock).subquery("held_words")
    # Without a talk to measure by, each row is as long as any.
    usual = sa.select(sa.func.nullif(sa.func.avg(talk.c.size), 0)).scalar_subquery()
    length = held.c.size / sa.func.coalesce(usual, sa.func.nullif(held.c.size, 0), 1)
    weight = sa.func.sum(held.c.weight)
    in_text = sa.select(
        held.c.graph_id, weight.label("weight"),
        (weight * _damped(sa.func.min(length))).label("score"),
    ).group_by(held.c.graph_id)
    if called is None:
        found = in_text.having(weight >= least).subquery("rows_by_words")
        rows = sa.select(found.c.graph_id, found.c.score, sa.false().label("named"))
        return WordRanks(rows.cte("word_ranks"), asked, least)
    by_text = in_text.subquery("rows_by_text")
    by_name = _named(asked_keys, told, called).subquery("rows_by_name")
    named = sa.func.coalesce(by_name.c.weight >= least, sa.false())
    rows = sa.select(
        sa.func.coalesce(by_text.c.graph_id, by_name.c.graph_id).label("graph_id"),
        (sa.func.coalesce(by_text.c.score, 0) + sa.func.coalesce(by_name.c.weight * _damped(0), 0))
        .label("score"), named.label("named"),
    ).select_from(by_text.outerjoin(by_name, by_name.c.graph_id == by_text.c.graph_id, full=True))
    return WordRanks(
        rows.where(sa.or_(by_text.c.weight >= least, named)).cte("word_ranks"), asked, least)


def asked_keys(unit: str, query: str, rooms: Collection[str]) -> Any:
    """What the index holds the words of `query` under in `rooms`, in one array."""
    words = _looked_up(query)
    room = sa.func.unnest(sa.cast(sorted(rooms), ARRAY(sa.Text))).table_valued(
        sa.column("room", sa.Text)).render_derived(name="asked_rooms")
    key = sa.select(sa.func.unnest(word_key(unit, room.c.room, words.c.word)).label(
        "key")).select_from(words.join(room, sa.true())).subquery("asked_room_keys")
    return sa.select(sa.func.array_agg(key.c.key)).scalar_subquery()


def _damped(length: Any) -> Any:
    return (_MOST + 1) / (1 + _MOST * (1 - _DAMPED + _DAMPED * length))


def _looked_up(query: str) -> Any:
    cut = sa.func.unnest(words_of(query, singles=False)).table_valued(
        "word", with_ordinality="place").render_derived(name="cut")
    return _cte(sa.select(cut.c.word).group_by(cut.c.word).order_by(
        sa.func.min(cut.c.place)).limit(_LOOKED_UP), "query_words")


def _keys(unit: str, words: Any, told: Any, talk: Any) -> Any:
    """What the index holds each word under, in each room there is a row of."""
    rooms = sa.union(sa.select(told.c.lineage_room), sa.select(talk.c.lineage_room)).subquery(
        "word_rooms")
    return _cte(sa.select(
        words.c.word, word_key(unit, rooms.c.lineage_room, words.c.word).label("key"),
    ).select_from(words.join(rooms, sa.true())), "word_keys")


def _weighed(words: Any, keys: Any, talk: Any, read: ClockSearch | None) -> tuple[Any, Any]:
    """The words to ask for with their weights, and what a row must hold of them to be found."""
    # Counted key by key, so that the many talks with a common word are never gathered.
    holds = _with_word(keys).correlate(keys).subquery("talks_with_word")
    held = sa.select(sa.func.count().label("talks")).select_from(
        holds.join(talk, talk.c.graph_id == holds.c.graph_id))
    if read is not None:
        held = held.where(talk.c.graph_id.not_in(sa.select(read.rows.c.graph_id)))
    count = held.lateral("talk_count")
    counts: Any = sa.select(keys.c.word, count.c.talks).select_from(keys.join(count, sa.true()))
    if read is not None:
        word = _words_then(read)
        counts = counts.union_all(sa.select(words.c.word, sa.func.count()).select_from(
            read.rows.join(talk, talk.c.graph_id == read.rows.c.graph_id).join(word, sa.true())
            .join(words, words.c.word == word.c.word)).group_by(words.c.word))
    counts = counts.subquery("words_counted")
    said = sa.select(counts.c.word, sa.func.sum(counts.c.talks).label("talks")).group_by(
        counts.c.word).subquery("words_said")
    # A word that nobody said weighs as one said once: among a few talks nothing tells how rare it
    # is, and it would outweigh every word that is there.
    talks = sa.func.greatest(said.c.talks, 1)
    every = sa.func.greatest(sa.select(sa.func.count()).select_from(talk).scalar_subquery(), 1)
    known = sa.func.coalesce(said.c.talks, 0) > 0
    weighed = _cte(sa.select(
        words.c.word, sa.func.ln(1 + (every - talks + 0.5) / (talks + 0.5)).label("weight"),
        known.label("known"), sa.func.row_number().over(
            partition_by=known, order_by=(talks, words.c.word)).label("place"),
    ).select_from(words.outerjoin(said, said.c.word == words.c.word)), "word_weights")
    w = weighed.c
    noise = sa.select(sa.func.coalesce(
        _COMMON * sa.func.max(w.weight).filter(w.known), 0)).scalar_subquery()
    asked = _cte(sa.select(w.word, w.weight, w.known).where(
        w.weight >= noise, sa.or_(~w.known, w.place <= _ASKED)), "asked_words")
    return asked, sa.select(sa.func.coalesce(
        _FOUND * sa.func.max(asked.c.weight).filter(asked.c.known), 0)).scalar_subquery()


def _with_word(keys: Any) -> sa.Select[Any]:
    return sa.select(GRAPH_SEARCH.c.graph_id).where(
        TEXT_WORDS.contains(array([keys.c.key]))).offset(0)


def _held(keys: Any, told: Any, clock: ClockSearch | None) -> Any:
    """Each word of `keys` with each row of the scope that holds it."""
    columns = (keys.c.word, keys.c.weight, told.c.graph_id, told.c.size)
    rows = _with_word(keys).lateral("rows_with_word")
    now = sa.select(*columns).select_from(keys.join(rows, sa.true()).join(
        told, told.c.graph_id == rows.c.graph_id))
    if clock is None:
        return now
    # The index holds a row's words of today; one that read otherwise at the clock is cut again.
    then, word = clock.rows.c, _words_then(clock)
    return now.where(told.c.graph_id.not_in(sa.select(then.graph_id))).union_all(
        sa.select(*columns).distinct().select_from(
            clock.rows.join(told, told.c.graph_id == then.graph_id).join(word, sa.true())
            .join(keys, keys.c.word == word.c.word)))


def _words_then(clock: ClockSearch) -> Any:
    """Each different word of a row of `clock`, as that has it."""
    return sa.select(sa.func.unnest(words_of(clock.rows.c.text_at, singles=True)).label(
        "word")).distinct().correlate(clock.rows).lateral("words_then")


def _named(keys: Any, told: Any, called: sa.ColumnElement[bool]) -> sa.Select[Any]:
    rows = sa.select(CLAIM.c.id).where(
        CALLED_WORDS.contains(array([keys.c.key])), CLAIM_IS_SHOWN, called,
    ).offset(0).lateral("claims_called")
    return sa.select(told.c.graph_id, sa.func.sum(keys.c.weight).label("weight")).select_from(
        keys.join(rows, sa.true()).join(told, told.c.graph_id == rows.c.id),
    ).group_by(told.c.graph_id)


def _cte(query: Any, name: str) -> Any:
    return query.cte(name).prefix_with("MATERIALIZED", dialect="postgresql")
