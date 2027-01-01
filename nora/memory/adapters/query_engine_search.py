"""Generate bounded live candidates for the graph engine."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_registration import MAY_BE_WORDS
from nora.domain.lineage import SAID
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_SEARCH
from nora.infra.sql.graph_revocations import withdrawn_messages
from nora.infra.sql.schema import EMBEDDING_INDEXED_DIMENSIONS
from nora.memory.adapters.query_engine_clock import ClockSearch, clock_search
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.adapters.query_engine_words import WordRanks, word_ranks
from nora.memory.domain.clock_projection import clock_projection
from nora.memory.domain.query_engine import (
    EXACT_VECTOR_SCOPE_ROWS,
    LEXICAL_SCOPE_ROWS,
    GraphReadTime,
    SeedWindow,
)
from nora.memory.domain.retrieval import RetrievalScope

# Keep enough initial breadth for a bounded candidate list even when some rows
# fail scope. A larger request can spend more, up to pgvector's supported cap.
_MIN_HNSW_BREADTH = 64
_MAX_HNSW_BREADTH = 1000
# Bound iterative work by the request, independently of unrelated table growth.
_HNSW_SCAN_LIMIT = 96
OUTSIDE_SEED_KEYS = 32
ROOM_KEY_READY = sa.text("""
    SELECT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = to_regclass('graph_search') AND conname = 'ck_graph_search_lineage_room'
          AND convalidated
    )
""")
_VECTOR_ROOM_TIME_READY = sa.text("""
    EXISTS (SELECT 1 FROM pg_index
        WHERE indexrelid = to_regclass('idx_graph_search_vector_room_time')
          AND indrelid = to_regclass('graph_search')
          AND indisvalid AND indisready AND indislive)
""")


@dataclass(frozen=True, slots=True)
class WindowCandidates:
    ids: tuple[str, ...] = ()
    overflow: bool = False


@dataclass(frozen=True, slots=True)
class SeedCandidates:
    ids: tuple[str, ...]
    exceeded: bool
    remaining: tuple[str, ...] = ()
    outside: WindowCandidates = WindowCandidates()


def _event_time() -> Any:
    search = GRAPH_SEARCH.c
    return sa.func.coalesce(search.occurred_at, search.asserted_at)


def _seed_range(time: GraphReadTime) -> tuple[Any, ...]:
    event = _event_time()
    end = time.seed_end
    upper = () if end is None else (event <= end,)
    window = time.seed_window
    return upper if window is None else (event >= window.since, *upper)


def _ann_settings(candidates: int) -> dict[str, str]:
    breadth = min(_MAX_HNSW_BREADTH, max(_MIN_HNSW_BREADTH, 2 * candidates))
    return {
        "hnsw.ef_search": str(breadth),
        "hnsw.iterative_scan": "relaxed_order",
        "hnsw.max_scan_tuples": str(max(_HNSW_SCAN_LIMIT, breadth)),
    }


def document_scope(time: GraphReadTime, audience: RetrievalScope | None) -> Any:
    # Only a live, explicitly shared destination may see the current document projection.
    if audience is None or time.event_ceiling is not None or time.system_at is not None:
        return sa.false()
    return GRAPH_SEARCH.c.origin_room.in_(sorted(audience.document_rooms))


def _search_scope(
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    *, outside: bool = False,
) -> tuple[Any, ...]:
    s = GRAPH_SEARCH.c
    filters: list[Any] = [s.unit == unit, s.table_name.is_not(None)]
    if outside:
        if time.event_ceiling is not None:
            filters.append(_event_time() <= time.event_ceiling)
    else:
        filters.extend(_seed_range(time))
    filters.append(sa.or_(s.table_name != "nora_act_outcome", document_scope(time, audience)))
    if audience is not None:
        filters.append(s.exposure != "operator")
        if audience.search_rooms is not None:
            filters.extend(_room_lineage_scope(audience))
        if audience.clearance is not None and (held := audience.clearance.before.records):
            filters.append(s.graph_id != sa.all_(sa.cast(sorted(held), ARRAY(sa.Text))))
    return tuple(filters)


def _room_lineage_scope(audience: RetrievalScope) -> tuple[Any, ...]:
    s = GRAPH_SEARCH.c
    permitted = audience.search_rooms or frozenset()
    return (_written_here(permitted), s.lineage_room.in_(sorted(permitted | {""})),
            *_told_alone(audience))


def may_be_told(audience: RetrievalScope, lineage: Any) -> sa.ColumnElement[bool]:
    """Whether a lineage holds nothing but what `Clearance` lets Nora tell here."""
    open_ = () if audience.clearance is None else audience.clearance.tellable
    return sa.type_coerce(lineage, JSONB).contained_by(
        sa.cast([entry.to_json() for entry in open_], JSONB))


def _told_alone(audience: RetrievalScope) -> tuple[Any, ...]:
    """Of a room that is searched for telling alone, only what may be told."""
    # So a closed row there neither takes a place nor counts.
    if audience.clearance is None or not audience.clearance.told:
        return ()
    s, rooms = GRAPH_SEARCH.c, audience.clearance.rooms
    return (sa.or_(
        sa.and_(_written_here(rooms), s.lineage_room.in_(sorted(rooms | {""}))),
        sa.and_(s.table_name.in_(MAY_BE_WORDS), may_be_told(audience, s.lineage)),
    ),)


def _written_here(permitted: frozenset[str]) -> sa.ColumnElement[bool]:
    """In a permitted room, or in none; an entity may only name a room."""
    s = GRAPH_SEARCH.c
    return sa.or_(s.origin_room.is_(None), s.origin_room.in_(sorted(permitted)),
                  s.table_name == "entity")


async def lexical_ids(
    conn: AsyncConnection,
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    query: str,
    *,
    titles: bool = False,
) -> SeedCandidates:
    scope = _lexical_key_count(unit, time, audience)
    clock = None if time.event_ceiling is None else clock_search(unit, time.event_ceiling)
    ranks = lexical_ranks(unit, time, audience, query, scope=scope, clock=clock, titles=titles)
    matches = ranks.rows
    ids = sa.select(sa.func.array_agg(aggregate_order_by(
        matches.c.graph_id, matches.c.score.desc(), matches.c.graph_id,
    ))).scalar_subquery()
    outside = _window_candidates(unit, time, audience, (), ranks, scope, clock)
    columns = () if outside is None else _witness_columns(outside)
    result = (await conn.execute(sa.select(scope.c.size, ids, *columns).where(sa.text("""
        EXISTS (SELECT 1 FROM pg_index
            WHERE indexrelid = to_regclass('idx_graph_search_lexical_room_time')
              AND indrelid = to_regclass('graph_search')
              AND indisvalid AND indisready AND indislive)
    """)))).one_or_none()
    if result is None:
        raise GraphReadError("lexical_room_index_unavailable")
    count, ranked_ids, *witness = result
    exceeded = count > LEXICAL_SCOPE_ROWS
    if exceeded and (audience is None or audience.search_rooms is None):
        raise GraphReadError("lexical_all_rooms_index_unavailable")
    return SeedCandidates(tuple(ranked_ids or ()), exceeded, outside=_window_result(witness))


def _lexical_key_count(
    unit: str, time: GraphReadTime, audience: RetrievalScope | None,
) -> sa.CTE:
    s = GRAPH_SEARCH.c
    limit = LEXICAL_SCOPE_ROWS + 1
    if audience is not None and audience.search_rooms is not None:
        stream = _newest_lexical_scope(unit, time, audience, (s.graph_id,), limit=limit)
    else:
        event_time = _event_time().label("event_time")
        # An all-rooms window has no time-ordered access path. Bound the raw
        # key stream first, then apply time before scoring a scope that fits.
        seed_time = time if time.seed_window is None else GraphReadTime(time.clock)
        stream = _lexical_range(unit, seed_time, (s.graph_id, event_time)).order_by(
            s.lineage_room, event_time.desc(), s.graph_id,
        ).limit(limit)
    return _counted(stream)


async def newest_scope(
    conn: AsyncConnection, stream: sa.Select[Any], audience: RetrievalScope | None,
) -> tuple[sa.CTE, bool]:
    """The newest keys of `stream`, a selection of `graph_search`, as many as a search by words
    ranks, and whether these are all of them."""
    keys = stream.add_columns(_event_time().label("event_time"))
    size, ids = (await conn.execute(sa.select(
        _counted(_newest(keys, audience, LEXICAL_SCOPE_ROWS + 1, "ranked_room_streams"))))).one()
    # Given on as they were read, so that the search does not look for them again.
    return sa.select(
        sa.literal(size).label("size"),
        sa.literal(ids or [], ARRAY(sa.Text)).label("sample_ids"),
    ).cte("lexical_scope_read"), size <= LEXICAL_SCOPE_ROWS


def _newest(
    stream: sa.Select[Any], audience: RetrievalScope | None, limit: int, name: str,
) -> sa.Select[Any]:
    if audience is not None and audience.search_rooms is not None:
        return _merge_room_keys((stream,), _permitted_room_keys(audience), limit, name)
    return stream.order_by(_event_time().desc(), GRAPH_SEARCH.c.graph_id).limit(limit)


def _counted(stream: sa.Select[Any]) -> sa.CTE:
    keys = stream.subquery("lexical_keys")
    sample = sa.type_coerce(sa.func.array_agg(aggregate_order_by(
        keys.c.graph_id, keys.c.event_time.desc(), keys.c.graph_id,
    )), ARRAY(sa.Text))
    return sa.select(sa.func.count().label("size"), sample.label("sample_ids")).cte(
        "lexical_scope_count",
    ).prefix_with("MATERIALIZED", dialect="postgresql")


def _talks(
    unit: str, time: GraphReadTime, audience: RetrievalScope | None, clock: ClockSearch | None,
) -> sa.Select[Any]:
    """The newest talks that these readers are surely told, in which words are weighed."""
    # Each was said in one room that is open to them, rests on nothing else and holds no message
    # that was withdrawn since. The time that is searched does not matter to how rare a word is.
    s = GRAPH_SEARCH.c
    # From the few withdrawn messages to the talks they were said in, once for every room.
    withdrawn = sa.select(EDGE.c.src_id).where(
        EDGE.c.unit == unit, EDGE.c.type == "cites", EDGE.c.state == "live",
        EDGE.c.dst_id.in_(withdrawn_messages(unit)),
    ).cte("withdrawn_talks").prefix_with("MATERIALIZED", dialect="postgresql")
    stream = sa.select(
        s.graph_id, s.lineage_room, sa.func.octet_length(s.text).label("size"),
        _event_time().label("event_time"),
    ).where(
        *_search_scope(unit, GraphReadTime(time.clock, time.event_ceiling), audience),
        s.table_name == "graph_exchange", s.state == "live",
        s.graph_id.not_in(sa.select(withdrawn.c.src_id)),
    )
    if clock is not None:
        stream = stream.where(s.graph_id.not_in(sa.select(clock.rows.c.graph_id)))
    if audience is not None:
        # Stored without a source, or with its own room as the only one: open where the room is.
        row = sa.func.jsonb_build_array
        own = [row(row("message", known, s.lineage_room)) for known in (None, SAID)]
        lines_open = audience.clearance is not None and not audience.clearance.before.lines_unread
        stream = stream.where(
            sa.true() if lines_open else sa.false(), s.origin_room.is_not(None),
            sa.or_(s.lineage == sa.cast(sa.literal("{}"), JSONB), sa.and_(
                s.lineage_room != "",
                s.lineage.in_((*own, sa.func.jsonb_build_object("row", own[0]))))))
    return _newest(stream, audience, LEXICAL_SCOPE_ROWS, "talk_room_streams")


def called_by(ceiling: datetime | None) -> sa.ColumnElement[bool]:
    """Whether what a claim is called counts: at a past clock, not when it was given after it."""
    if ceiling is None:
        return sa.true()
    return sa.or_(CLAIM.c.parts_checked_at.is_(None), CLAIM.c.parts_checked_at <= ceiling)


def lexical_ranks(
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    query: str,
    *,
    scope: sa.CTE | None = None,
    clock: ClockSearch | None = None,
    titles: bool = False,
    shown: ClockSearch | None = None,
) -> WordRanks:
    """Rank text after fetching only the keys in the scope's newest prefix. With `titles`, a
    claim is also matched on what it is called and the value it states. Each row `shown`
    otherwise than it is stored is matched, and weighs, by what it is shown with."""
    s, read = GRAPH_SEARCH.c, clock or shown
    if scope is None:
        scope = _lexical_key_count(unit, time, audience)
    sample = sa.select(scope.c.sample_ids[1:LEXICAL_SCOPE_ROWS])
    if audience is None or audience.search_rooms is None:
        sample = sample.where(scope.c.size <= LEXICAL_SCOPE_ROWS)
    # A single array seek over these keys avoids scanning the heap and sorting
    # the whole scope to find its prefix, or descending the primary key per row.
    ids = sa.cast(sample.scalar_subquery(), ARRAY(sa.Text))
    rows = sa.select(s.graph_id).select_from(
        GRAPH_SEARCH if read is None else read.joined(),
    ).where(s.graph_id == sa.any_(ids), *_search_scope(unit, time, audience))
    called = called_by(time.event_ceiling) if titles else None
    if called is not None and shown is not None:
        called = sa.and_(called, CLAIM.c.id.not_in(sa.select(shown.rows.c.graph_id)))
    return word_ranks(unit, query, rows, _talks(unit, time, audience, clock), clock=read,
                      called=called, weighed_as_read=shown is not None)


def _lexical_range(unit: str, time: GraphReadTime, columns: tuple[Any, ...]) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    return sa.select(*columns).where(s.unit == unit, s.table_name.is_not(None),
                                     *_seed_range(time))


def _newest_lexical_scope(
    unit: str, time: GraphReadTime, audience: RetrievalScope, columns: tuple[Any, ...], *,
    limit: int = LEXICAL_SCOPE_ROWS,
) -> sa.Select[Any]:
    event_time = _event_time().label("event_time")
    stream = _lexical_range(unit, time, (*columns, event_time)).where(
        _written_here(audience.search_rooms or frozenset()), *_told_alone(audience))
    # Merge the ordered room streams lazily. The prefix costs at most its
    # budget, one lookahead per requested key, and one witness row.
    return _merge_room_keys((stream,), _permitted_room_keys(audience), limit,
                            "lexical_room_streams")


def _merge_room_keys(
    streams: tuple[sa.Select[Any], ...], keys: tuple[str, ...], limit: int, name: str,
) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    parts = [
        stream.where(s.lineage_room == key).order_by(
            _event_time().desc(), s.graph_id,
        ).limit(limit)
        for stream in streams for key in keys
    ]
    if len(parts) == 1:
        return parts[0]
    merged = sa.union_all(*parts).subquery(name)
    return sa.select(*merged.c).order_by(
        merged.c.event_time.desc(), merged.c.graph_id,
    ).limit(limit)


def _permitted_room_keys(audience: RetrievalScope) -> tuple[str, ...]:
    return tuple(sorted((audience.search_rooms or frozenset()) | {""}))


def _has_keys(audience: RetrievalScope | None) -> bool:
    return audience is not None and audience.search_rooms is not None


def _outside_sides(window: SeedWindow, ceiling: datetime | None) -> tuple[Any, ...]:
    event = _event_time()
    if ceiling is None:
        return event < window.since, event > window.until
    older = sa.and_(event < window.since, event <= ceiling)
    if ceiling <= window.until:
        return (older,)
    return older, sa.and_(event > window.until, event <= ceiling)


def _window_candidates(
    unit: str, time: GraphReadTime, audience: RetrievalScope | None,
    model_rows: tuple[Any, ...], words: WordRanks | None, scope: sa.CTE,
    clock: ClockSearch | None = None,
) -> sa.CTE | None:
    window = time.seed_window
    if window is None:
        return None
    s = GRAPH_SEARCH.c
    sides = _outside_sides(window, time.event_ceiling)
    # Count visits to the raw key stream, including rows later rejected by admission.
    base_filters = model_rows or (s.table_name.is_not(None),)
    stream = sa.select(s.graph_id, _event_time().label("event_time")).where(
        s.unit == unit, *base_filters,
    )
    if audience is not None and audience.search_rooms is not None:
        # One overflow key, with at most one more lookahead per side and room.
        keys = _merge_room_keys(
            tuple(stream.where(side, _written_here(audience.search_rooms), *_told_alone(audience))
                  for side in sides),
            _permitted_room_keys(audience), OUTSIDE_SEED_KEYS + 1, "outside_room_streams",
        )
    else:
        cap = EXACT_VECTOR_SCOPE_ROWS if model_rows else LEXICAL_SCOPE_ROWS
        raw_ids = sa.cast(sa.select(scope.c.sample_ids).scalar_subquery(), ARRAY(sa.Text))
        keys = stream.where(
            sa.select(scope.c.size <= cap).scalar_subquery(), s.graph_id == sa.any_(raw_ids),
            sa.or_(*sides),
        ).order_by(_event_time().desc(), s.graph_id).limit(OUTSIDE_SEED_KEYS + 1)
    sampled = keys.cte("outside_window_keys").prefix_with("MATERIALIZED", dialect="postgresql")
    ordered = sa.select(sampled.c.graph_id).order_by(
        sampled.c.event_time.desc(), sampled.c.graph_id,
    ).limit(OUTSIDE_SEED_KEYS)
    selected = sa.func.array(ordered.scalar_subquery(), type_=ARRAY(sa.Text))
    checked = sa.select(s.graph_id).where(
        s.graph_id == sa.any_(selected), *_search_scope(unit, time, audience, outside=True),
    )
    if words is not None and clock is not None:
        checked = checked.select_from(clock.joined()).where(words.holds(clock.text))
    elif words is not None:
        checked = checked.where(words.holds(s.text))
    return sa.select(
        sa.select(sa.func.array_agg(checked.subquery().c.graph_id)).scalar_subquery().label("ids"),
        sa.select(sa.func.count() > OUTSIDE_SEED_KEYS).select_from(sampled)
        .scalar_subquery().label("overflow"),
    ).cte("outside_window_witnesses")


def _witness_columns(witness: sa.CTE) -> tuple[sa.ScalarSelect[Any], sa.ScalarSelect[Any]]:
    ids = sa.select(witness.c.ids).scalar_subquery()
    overflow = sa.select(witness.c.overflow).scalar_subquery()
    return ids, overflow


def _window_result(row: list[Any] | tuple[Any, ...]) -> WindowCandidates:
    if not row:
        return WindowCandidates()
    ids, overflow = row
    return WindowCandidates(tuple(ids or ()), overflow)


async def stored_vector(
    conn: AsyncConnection, unit: str, time: GraphReadTime, model: str, graph_id: str,
) -> list[float] | None:
    """The vector `model` made of an admitted row, none where its text at the clock was another."""
    s = GRAPH_SEARCH.c
    stands = () if time.event_ceiling is None else (clock_search(unit, time.event_ceiling).stands,)
    return await conn.scalar(sa.select(s.embedding).where(
        s.unit == unit, s.graph_id == graph_id, s.embedding_model == model, *stands))


async def vector_ids(
    conn: AsyncConnection,
    unit: str,
    time: GraphReadTime,
    audience: RetrievalScope | None,
    model: str,
    vector: list[float],
    candidates: int,
) -> SeedCandidates:
    s = GRAPH_SEARCH.c
    model_rows = (s.embedding_model == model, s.embedding.is_not(None))
    eligibility = _search_scope(unit, time, audience)
    if time.event_ceiling is not None:
        # A vector stands for a row at the clock only when embedded from its text then.
        clock = clock_search(unit, time.event_ceiling)
        eligibility = (*eligibility, clock.stands)
        await _note_lexical_only(conn, unit, time, audience, model_rows, clock)
    scoped = await _exact_vector_scope(
        conn, unit, time, model_rows, eligibility, vector, audience, candidates,
    )
    if not scoped.exceeded:
        return scoped
    if time.seed_window is not None and not _has_keys(audience):
        raise GraphReadError("vector_all_rooms_window_index_unavailable")
    approximate = await _approximate_vector_ids(
        conn, (*model_rows, *eligibility), vector, candidates,
    )
    return SeedCandidates(approximate, True, outside=scoped.outside)


async def _note_lexical_only(
    conn: AsyncConnection, unit: str, time: GraphReadTime, audience: RetrievalScope | None,
    model_rows: tuple[Any, ...], clock: ClockSearch,
) -> None:
    """Record the rows in a vector search's scope left to lexical search at the clock."""
    withheld, at = clock_projection(), time.event_ceiling
    if withheld is None or at is None:
        return
    s = GRAPH_SEARCH.c
    keys = _ordered_vector_keys(unit, time, model_rows, audience).cte("clock_vector_keys")
    size = await conn.scalar(sa.select(sa.func.count()).select_from(keys))
    if size is None or size > EXACT_VECTOR_SCOPE_ROWS:
        withheld.uncounted_vector_scopes += 1
        return
    state = clock.rows.c
    rows = (await conn.execute(sa.select(s.graph_id, state.still_open).select_from(
        GRAPH_SEARCH.join(clock.rows, state.graph_id == s.graph_id),
    ).where(
        s.unit == unit, s.graph_id.in_(sa.select(keys.c.graph_id)),
        *_search_scope(unit, time, audience), ~state.stands,
    ))).all()
    withheld.note("lexical_only_open", (key for key, still_open in rows if still_open))
    withheld.note("lexical_only_revised", (key for key, still_open in rows if not still_open))


async def _approximate_vector_ids(
    conn: AsyncConnection, filters: tuple[Any, ...], vector: list[float], candidates: int,
) -> tuple[str, ...]:
    # Filtering follows index exploration, so breadth exceeds the returned work cap.
    settings = _ann_settings(candidates)
    ready = await conn.scalar(sa.select(sa.true(), *(
        sa.func.set_config(name, value, True) for name, value in settings.items()
    )).where(sa.text("""EXISTS (
        SELECT 1 FROM pg_index
        WHERE indexrelid = to_regclass('idx_graph_search_embedding_256')
          AND indrelid = to_regclass('graph_search')
          AND indisvalid AND indisready AND indislive
    )""")))
    if ready is not True:
        raise GraphReadError("vector_index_unavailable")
    dimensions = EMBEDDING_INDEXED_DIMENSIONS
    s = GRAPH_SEARCH.c
    short = sa.cast(
        sa.func.subvector(
            s.embedding,
            sa.literal_column("1"),
            sa.literal_column(str(dimensions)),
        ),
        HALFVEC(dimensions),
    )
    nearest = (
        sa.select(s.graph_id, s.embedding)
        # Room/model keys are access conditions on the exact path. Keep them
        # as one boolean filter here so a scope index cannot drive a full sort.
        .where(sa.case((sa.and_(*filters), sa.true()), else_=sa.false()))
        .order_by(short.cosine_distance(vector[:dimensions]))
        .limit(candidates)
        .cte("ann_vector_candidates")
        .prefix_with("MATERIALIZED", dialect="postgresql")
    )
    return tuple(
        await conn.scalars(
            sa.select(nearest.c.graph_id).order_by(
                nearest.c.embedding.cosine_distance(vector),
                nearest.c.graph_id,
            )
        )
    )


async def _exact_vector_scope(
    conn: AsyncConnection, unit: str, time: GraphReadTime, model_rows: tuple[Any, ...],
    eligibility: tuple[Any, ...], vector: list[float], audience: RetrievalScope | None,
    candidates: int,
) -> SeedCandidates:
    s = GRAPH_SEARCH.c
    # Count the whole key stream because even ineligible keys cost work.
    keys = _ordered_vector_keys(unit, time, model_rows, audience).subquery()
    count = sa.select(
        sa.func.count().label("size"), sa.func.array_agg(keys.c.graph_id).label("sample_ids"),
    ).cte(
        "vector_scope_count",
    ).prefix_with("MATERIALIZED", dialect="postgresql")
    fits = sa.select(count.c.size <= EXACT_VECTOR_SCOPE_ROWS).scalar_subquery()
    ids = sa.cast(sa.select(count.c.sample_ids).scalar_subquery(), ARRAY(sa.Text))
    distance = s.embedding_prefix.cosine_distance(vector[:EMBEDDING_INDEXED_DIMENSIONS])
    # Fetch prefixes through one primary-key array lookup. The room stream is
    # read only once, and an oversized stream never fetches its prefixes.
    scope = sa.select(
        s.graph_id, sa.and_(*eligibility).label("eligible"), distance.label("distance"),
    ).where(fits, s.unit == unit, s.graph_id == sa.any_(ids)).cte(
        "vector_scope_sample",
    ).prefix_with("MATERIALIZED", dialect="postgresql")
    first = sa.select(scope.c.graph_id).where(scope.c.eligible).order_by(
        scope.c.distance, scope.c.graph_id,
    ).limit(candidates)
    prefix = first.cte("exact_vector_shortlist").prefix_with("MATERIALIZED", dialect="postgresql")
    # Read full vectors only after the bounded prefix shortlist has been selected.
    score = sa.select(s.embedding.cosine_distance(vector).label("distance")).where(
        s.unit == unit, *model_rows, s.graph_id == prefix.c.graph_id,
    ).limit(1).lateral()
    ranked = sa.select(prefix.c.graph_id, score.c.distance).select_from(
        prefix.join(score, sa.true()),
    ).cte("exact_vector_ranks").prefix_with("MATERIALIZED", dialect="postgresql")
    scored = ranked.c.graph_id.is_not(None)
    matches = sa.select(
        scope.c.graph_id, scope.c.eligible, scored.label("ranked"),
        ranked.c.distance.label("full_distance"),
        sa.case((~scored, scope.c.distance)).label("prefix_distance"),
    ).select_from(scope.outerjoin(ranked, scope.c.graph_id == ranked.c.graph_id))
    overflow = sa.select(sa.cast(sa.null(), sa.Text), sa.false(), sa.false(), sa.null(), sa.null())
    witness = _window_candidates(unit, time, audience, model_rows, None, count)
    columns: tuple[Any, ...]
    if witness is None:
        result = matches.union_all(overflow.where(~fits)).subquery()
        columns = ()
    else:
        columns = (sa.cast(sa.null(), ARRAY(sa.Text)).label("witness_ids"),
                   sa.cast(sa.null(), sa.Boolean).label("witness_overflow"))
        # A separate control row carries the witness once, including when no
        # in-window keys exist or the exact branch exceeds its budget.
        metadata = sa.select(
            sa.cast(sa.null(), sa.Text), sa.false(), fits, sa.null(), sa.null(),
            *_witness_columns(witness),
        )
        result = matches.add_columns(*columns).union_all(metadata).subquery()
        columns = (result.c.witness_ids, result.c.witness_overflow)
    statement = sa.select(result.c.graph_id, result.c.eligible, result.c.ranked, *columns).order_by(
        result.c.full_distance.nulls_last(), result.c.prefix_distance, result.c.graph_id,
    )
    if witness is not None:
        statement = statement.where(_VECTOR_ROOM_TIME_READY)
    rows = list((await conn.execute(statement)).all())
    outside = WindowCandidates()
    exceeded = False
    if witness is not None:
        if not rows:
            raise GraphReadError("vector_room_time_index_unavailable")
        metadata_row = rows.pop()
        outside = _window_result((metadata_row.witness_ids, metadata_row.witness_overflow))
        exceeded = not metadata_row.ranked
    elif rows and rows[0].graph_id is None:
        return SeedCandidates((), True)
    return SeedCandidates(
        tuple(row.graph_id for row in rows if row.ranked), exceeded,
        tuple(row.graph_id for row in rows if row.eligible and not row.ranked), outside,
    )


def _ordered_vector_keys(
    unit: str, time: GraphReadTime, model_rows: tuple[Any, ...], audience: RetrievalScope | None,
) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    room = s.lineage_room
    newest = _event_time().label("event_time")
    stream = sa.select(s.graph_id, newest).where(s.unit == unit, *model_rows)
    limit = EXACT_VECTOR_SCOPE_ROWS + 1
    if audience is not None and audience.search_rooms is not None:
        stream = stream.where(room.in_(_permitted_room_keys(audience)), *_told_alone(audience))
    elif time.seed_window is not None:
        # Unscoped window reads need the raw pre-ceiling keys for their witness.
        time = GraphReadTime(time.clock, time.event_ceiling)
    return stream.where(*_seed_range(time)).order_by(room, newest.desc(), s.graph_id).limit(limit)


async def rerank_vector_ids(
    conn: AsyncConnection, unit: str, model: str, vector: list[float], ids: tuple[str, ...],
) -> tuple[str, ...]:
    """Read full vectors only for the shortlisted, admitted graph IDs."""
    if not ids:
        return ()
    s = GRAPH_SEARCH.c
    ranked = tuple(await conn.scalars(sa.select(s.graph_id).where(
        s.unit == unit, s.graph_id.in_(ids), s.embedding_model == model, s.embedding.is_not(None),
    ).order_by(s.embedding.cosine_distance(vector), s.graph_id)))
    # A resolved head may have no embedding of its own yet. Keep its prefix
    # position relative to the other unembedded heads.
    return tuple(dict.fromkeys((*ranked, *ids)))
