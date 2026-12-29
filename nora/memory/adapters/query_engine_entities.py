"""The entities nearest to a meaning, every version of an entity, and the newest notes about it."""

from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

from nora.domain.lineage import ACQUAINTANCE
from nora.domain.names import name_key
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, GRAPH_SEARCH
from nora.infra.sql.graph_revocations import graph_visible
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_matches import (
    _indexed,
    _told,
    exact_matches,
    ranked_matches,
)
from nora.memory.adapters.query_engine_seeds import confirm_seeds
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import (
    LEXICAL_SCOPE_ROWS,
    GraphReadResult,
    GraphRow,
    GraphStop,
)
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalUnavailableError

#: For one name: how many entities a search brings, and how many notes lead to what they are about.
LIKE_ROWS, LIKE_NOTES = 40, 5


def is_thing(entity: Any) -> sa.ColumnElement[bool]:
    """Whether an entity is no pointer and nobody: an acquaintance has itself among its limits."""
    itself = sa.func.jsonb_path_exists(
        sa.cast(entity.lineage, JSONB),
        sa.cast(sa.literal(f'$.** ? (@[0] == "{ACQUAINTANCE}" && @[1] == $id)'), JSONPATH),
        sa.func.jsonb_build_object("id", entity.id))
    return sa.and_(entity.pointer_kind.is_(None), itself.is_not(True))


async def entities_like(
    read: SqlGraphRead, names: Mapping[str, Sequence[str]], vectors: Mapping[str, list[float]],
    model: str | None,
) -> dict[str, tuple[str, ...]]:
    """The things each name may mean, as they are now: those of that very name, by any name,
    then what the newest notes with the name are about, what is near it and what has its words."""
    e = ENTITY.c
    rows = await read._conn.execute(sa.select(e.id, e.name, e.aliases).where(
        e.unit == read.unit, is_thing(e), graph_visible(ENTITY)).order_by(e.asserted_at, e.id))
    things = {row.id: {name_key(name) for name in (row.name, *(row.aliases or ())) if name}
              for row in rows}
    found = {}
    for key, those in names.items():
        ask = RetrievalAnchors(query=those[0], kind="entity")
        ids = [id_ for id_, called in things.items() if called & {*map(name_key, those)}]
        notes, *_ = await exact_matches(
            read, RetrievalAnchors(exact_terms=(key,), kind="claim"), LIKE_NOTES)
        links, _ = await read.edge_batch(tuple(note.graph_id for note in notes), ("about",))
        if links.status == "unavailable":
            raise RetrievalUnavailableError(links.cause or "edges_unavailable")
        ids += [link.edge.target for link in links.values if link.edge]
        if key in vectors:
            ids += [row.graph_id for row in (await ranked_matches(
                read, ask, LIKE_ROWS, model=model, embedding=vectors[key]))[0]]
        ids += [row.graph_id for row in (await ranked_matches(read, ask, LIKE_ROWS))[0]]
        opened = await read._open(tuple(id_ for id_ in dict.fromkeys(ids) if id_ in things),
                                  "structure")
        heads, _ = await advance_revisions(read, {row.graph_id: row for row, _ in opened})
        found[key] = tuple(dict.fromkeys(
            head.graph_id for row, _ in opened if (head := heads.get(row.graph_id)) is not None
            and head.state == "admitted" and not head.deleted_source))
    return found


async def nearest_entities(
    read: SqlGraphRead, embedding: list[float], model: str, places: int,
) -> GraphReadResult[GraphRow]:
    """The things nearest in meaning, however far, since a name is no text. No person, room, unit
    or Nora is among them. How old they may be is the window of the read."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    s, e = GRAPH_SEARCH.c, ENTITY.c
    query = _indexed(read, RetrievalAnchors(kind="entity")).where(
        s.embedding_model == model, s.embedding.is_not(None), s.graph_id.in_(sa.select(e.id).where(
            e.unit == read.unit, is_thing(e))),
    ).order_by(s.embedding.cosine_distance(embedding), s.graph_id).limit(LEXICAL_SCOPE_ROWS)
    ids = tuple(await read._conn.scalars(query))
    rows, cut, _ = await confirm_seeds(read, ids, limit=places)
    return GraphReadResult("partial" if cut else "ok", rows,
                           GraphStop("revisions", "revision_hops") if cut else None)


async def versions_of(
    read: SqlGraphRead, heads: tuple[str, ...],
) -> tuple[dict[str, list[str]], bool]:
    """Under each entity its own id and those of what it replaced or took in, as far as the readers
    may know of it; and whether these are all."""
    head_of, newer = {head: head for head in heads}, heads
    e, m = ENTITY.c, EDGE.c
    for hop in range(read._budget.revision_hops + 1):
        found = (await read._conn.execute(sa.select(
            e.id, e.replaces, e.replaces,
        ).where(e.unit == read.unit, e.id.in_(newer), e.replaces.is_not(None)).union_all(sa.select(
            m.dst_id, m.src_id, m.id,
        ).where(m.unit == read.unit, m.dst_id.in_(newer), m.type == "merged_into",
                m.state == "live")))).all()
        known = {row.graph_id for row, _ in await read._open(
            tuple({key for _, *keys in found for key in keys}), "structure")}
        before = {older: head_of[head] for head, older, link in found
                  if {older, link} <= known and older not in head_of}
        if not before or hop == read._budget.revision_hops:
            break
        head_of |= before
        newer = tuple(before)
    versions: dict[str, list[str]] = {head: [] for head in heads}
    for key, head in head_of.items():
        versions[head].append(key)
    return versions, not before


async def notes_about(read: SqlGraphRead, versions: list[str], places: int) -> list[str]:
    """The newest notes about any version of an entity that the readers may be told."""
    c, e = CLAIM.c, EDGE.c
    end, time = read._time.seed_end, read._time
    at = time.event_ceiling or time.system_at or time.clock
    about = sa.select(e.src_id).where(
        e.unit == read.unit, e.dst_id.in_(versions), e.type == "about", e.state == "live",
        sa.func.coalesce(e.occurred_at, e.asserted_at) <= end,
        graph_visible(EDGE), not_about_sighting(e))
    notes = sa.select(c.id).where(
        c.unit == read.unit, c.id.in_(about), c.state == "live",
        sa.or_(c.valid_to.is_(None), c.valid_to > at),  # one that is over would take a place
        sa.func.coalesce(c.occurred_at, c.asserted_at) <= end, graph_visible(CLAIM),
    ).order_by(c.asserted_at.desc(), c.id)
    return [row.graph_id for row in (await _told(read, notes, places)).rows[:places]]
