"""The entities nearest to a meaning, every version of an entity, and the newest notes about it."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH, array

from nora.domain.lineage import ACQUAINTANCE
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, ENTITY, GRAPH_SEARCH
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_matches import _indexed
from nora.memory.adapters.query_engine_readable import perhaps_readable
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import (
    REVISIONS_FOLLOWED,
    GraphReadResult,
    GraphRow,
)
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalUnavailableError


async def nearest_entities(
    read: SqlGraphRead, embedding: list[float], model: str, places: int,
) -> GraphReadResult[GraphRow]:
    """The things nearest in meaning, however far, since a name is no text. No person, room, unit
    or Nora is among them. How old they may be is the window of the read."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    s, e = GRAPH_SEARCH.c, ENTITY.c
    person = sa.func.jsonb_path_exists(sa.cast(e.lineage, JSONB), sa.cast(
        sa.literal(f'$.** ? (@ == "{ACQUAINTANCE}")'), JSONPATH))
    query = sa.select(s.graph_id).where(
        *_indexed(read, RetrievalAnchors(kind="entity")),
        s.embedding_model == model, s.embedding.is_not(None), s.graph_id.in_(sa.select(e.id).where(
            e.unit == read.unit, e.pointer_kind.is_(None), person.is_not(True))),
    ).order_by(s.embedding.cosine_distance(embedding), s.graph_id)
    found = (await find(read, query, places, current=True,
                        keep=lambda row: read._time.admits_seed(row.event_time))).answer()
    return found.carrying(found.values[:places])


async def versions_of(
    read: SqlGraphRead, heads: tuple[str, ...],
) -> tuple[dict[str, list[str]], bool]:
    """Under each entity its own id and those of what it replaced or took in, as far as the readers
    may know of it; and whether these are all."""
    head_of, newer = {head: head for head in heads}, heads
    e, m = ENTITY.c, EDGE.c
    for hop in range(REVISIONS_FOLLOWED + 1):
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
        if not before or hop == REVISIONS_FOLLOWED:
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
    notes = sa.select(c.id, array([e.id]).label("link")).join(
        EDGE, sa.and_(e.unit == c.unit, e.src_id == c.id)).where(
        *perhaps_readable(CLAIM, read.unit, read._clearance), c.state == "live",
        e.dst_id.in_(versions), e.type == "about", e.state == "live", not_about_sighting(e),
        sa.func.coalesce(e.occurred_at, e.asserted_at) <= end,
        sa.or_(c.valid_to.is_(None), c.valid_to > at),  # one that is over would take a place
        sa.func.coalesce(c.occurred_at, c.asserted_at) <= end,
    ).order_by(c.asserted_at.desc(), c.id)
    return [row.graph_id for _, row in (await find(read, notes, places)).but_unread()[:places]]
