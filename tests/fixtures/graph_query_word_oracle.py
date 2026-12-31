"""Rank rows by the words of a query in Python, apart from the statement that does it."""

import re
from collections import Counter
from math import log
from statistics import mean

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS

_TALKS = sa.text("""
    SELECT text FROM graph_search
     WHERE unit = :unit AND table_name = 'graph_exchange' AND state = 'live'
       AND (CAST(:at AS timestamptz) IS NULL OR coalesce(occurred_at, asserted_at) <= :at)
       AND (:every_room OR origin_room IS NOT NULL AND lineage = '{}' OR
            origin_room IS NOT NULL AND lineage_room <> '' AND lineage IN (
            jsonb_build_array(jsonb_build_array('message', NULL, lineage_room)),
            jsonb_build_array(jsonb_build_array('message', 'said', lineage_room)),
            jsonb_build_object('row', jsonb_build_array(
                jsonb_build_array('message', NULL, lineage_room)))))
     ORDER BY coalesce(occurred_at, asserted_at) DESC, graph_id LIMIT :newest
""").bindparams(sa.bindparam("at", type_=sa.DateTime(timezone=True)))


async def word_oracle(conn, query, scope, *, unit, at, slots, every_room=False):
    """The first `slots` of the ids in `scope`: those that hold most of the rare words.

    The fixtures are in English, withdraw no message and keep nothing back from their readers."""
    s = GRAPH_SEARCH.c
    rows = (await conn.execute(sa.select(s.graph_id, s.text).where(
        s.unit == unit, s.graph_id == sa.any_(sa.cast(scope, ARRAY(sa.Text)))))).all()
    talks = tuple(await conn.scalars(_TALKS, {
        "unit": unit, "at": at, "every_room": every_room, "newest": LEXICAL_SCOPE_ROWS}))
    said = Counter(word for talk in talks for word in _words(talk))
    every = max(len(talks), 1)
    weights = {word: log(1 + (every - max(said[word], 1) + 0.5) / (max(said[word], 1) + 0.5))
               for word in _words(query)}
    common = 0.25 * max((weight for word, weight in weights.items() if said[word]), default=0)
    weights = {word: weight for word, weight in weights.items() if weight >= common}
    usual = mean(len(talk.encode()) for talk in talks) if talks else None
    found = []
    for graph_id, text in rows:
        held = sum(weights.get(word, 0) for word in _words(text or ""))
        if weights and held >= 0.5 * max(weights.values()):
            length = len(text.encode()) / usual if usual else 1
            score = held * 2.2 / (1 + 1.2 * (0.25 + 0.75 * length))
            found.append((-round(score, 9), graph_id))
    return tuple(graph_id for _, graph_id in sorted(found)[:slots])


def _words(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))
