"""Candidate scans for literal coverage and ranked graph search."""

import asyncio
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, array

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.record_store import _latest_edit
from nora.infra.sql.schema import MESSAGES, METADATA
from nora.memory.adapters.query_engine_clock import clock_search, join_held_episode
from nora.memory.adapters.query_engine_find import GONE, find, whole
from nora.memory.adapters.query_engine_held import place_at
from nora.memory.adapters.query_engine_ranges import never_sent
from nora.memory.adapters.query_engine_readable import of_rooms, of_table, readable
from nora.memory.adapters.query_engine_rows import _stay_kind, _stay_label, content_image
from nora.memory.adapters.query_engine_search import _search_scope, lexical_ids
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.query_engine_told import _stands, lineage_now
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import GraphReadResult, GraphRow, GraphStop
from nora.memory.domain.registration import (
    EPISODE_SOURCES,
    ITEM_SOURCES,
    ROLLUP_CONTENT_FIELDS,
    SEARCHABLE_SOURCES,
)
from nora.memory.domain.retrieval import (
    CLAIM_SHARES,
    DEFAULT_EXACT_SEARCH_SOURCES,
    SEARCH_KINDS,
    Candidates,
    RetrievalAnchors,
    RetrievalUnavailableError,
)

# Measured on some 4,000 notes and talks: what a question means lies up to 0.49 from it, and
# what lies nearest to a question about nothing in them begins at 0.54.
_SEMANTIC_DISTANCE = 0.50


def _literal(column: Any, terms: tuple[str, ...]) -> sa.ColumnElement[bool]:
    values = sa.bindparam(None, [term.lower() for term in terms], type_=ARRAY(sa.Text))
    term = sa.func.unnest(values).column_valued("exact_term")
    return sa.exists(sa.select(1).where(sa.func.strpos(sa.func.lower(column), term) > 0))


def _indexed(
    read: SqlGraphRead, request: RetrievalAnchors, *, outside: bool = False,
) -> tuple[sa.ColumnElement[bool], ...]:
    """What of the search table a request asks for."""
    s, scope = GRAPH_SEARCH.c, read._audience.scope if read._audience is not None else None
    return (
        *_search_scope(read.unit, read._time, scope, outside=outside),
        s.table_name != "messages", s.state.not_in(GONE),
        *(() if request.kind is None else (s.table_name.in_(SEARCH_KINDS[request.kind]),)),
        *((s.identities.overlap(list(request.person_ids)),) if request.person_ids else ()))


def _messages(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    m, window, end = MESSAGES.c, read._time.seed_window, read._time.seed_end
    if window is None or end is None:
        raise RetrievalUnavailableError("search_window_unavailable")
    start_ms, end_ms = int(window.since.timestamp() * 1000), int(end.timestamp() * 1000)
    ceiling = read._time.event_ceiling
    latest = _latest_edit(edits_before=int(ceiling.timestamp() * 1000) if ceiling else None)
    has_edit = latest.c.ts.is_not(None)
    statement = sa.select(m.graph_id).select_from(MESSAGES.outerjoin(latest, sa.true())).where(
        *readable(MESSAGES, read.unit, read._clearance, lineage=lineage_now(ceiling)),
        m.ts.between(start_ms, end_ms), m.graph_id.is_not(None),
        sa.or_(~has_edit, sa.and_(latest.c.exposure == m.exposure, latest.c.lineage == m.lineage)),
        sa.not_(never_sent(m)), _stands(m.id, end),
    )
    if read._audience is not None and request.this_room:
        statement = statement.where(of_rooms(MESSAGES, read._audience.aliases))
    for people in filter(None, (request.person_ids, request.sender_ids)):
        statement = statement.where(m.identities.overlap(list(people)))
    if request.exact_terms:
        statement = statement.where(_literal(
            sa.case((has_edit, latest.c.body), else_=m.body), request.exact_terms))
    return statement


def _exchange_citations(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    """Exchanges whose in-scope member messages hold an exact term."""
    # What was taken back of a talk closes the talk itself, so its link is not asked about.
    e, x = EDGE.c, GRAPH_EXCHANGE.c
    matched = _messages(read, request).subquery("exchange_exact_messages")
    ceiling = read._time.event_ceiling
    return sa.select(e.src_id).select_from(
        EDGE.join(matched, e.dst_id == matched.c.graph_id).join(
            GRAPH_EXCHANGE, sa.and_(x.graph_id == e.src_id, x.unit == e.unit),
        ),
    ).where(
        *readable(GRAPH_EXCHANGE, read.unit, read._clearance),
        e.unit == read.unit, e.type == "cites", e.state == "live", x.state == "live",
        *(() if ceiling is None else (
            sa.func.coalesce(e.occurred_at, e.asserted_at) <= ceiling,)),
    ).distinct()


def _by_turns(rows: Iterable[GraphRow], whose: Callable[[GraphRow], str]) -> list[GraphRow]:
    """The first row of each, then the second of each, and so on, in the order they came."""
    turns: Counter[str] = Counter()
    order = []
    for row in rows:
        order.append((turns[whose(row)], row))
        turns[whose(row)] += 1
    return [row for _, row in sorted(order, key=lambda turn: turn[0])]


def _priority(row: GraphRow) -> tuple[int, float, str]:
    order = {"claim": 0, "entity": 1, "aggregate": 2, "intention": 3, "item": 4}
    recency = -row.event_time.timestamp() if row.event_time else 0
    return order.get(row.kind, 5), recency, row.graph_id


async def exact_matches(
    read: SqlGraphRead, request: RetrievalAnchors,
) -> GraphReadResult[GraphRow]:
    """All that holds one of the exact terms or is of the kind or person asked for, in the order of
    what is worked out, and then the newest first."""
    if read._time.system_at is not None or read._time.seed_window is None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    s = GRAPH_SEARCH.c
    kinds = SEARCH_KINDS[request.kind] if request.kind is not None else DEFAULT_EXACT_SEARCH_SOURCES
    rollups = tuple(kind for kind in kinds if kind in ROLLUP_CONTENT_FIELDS)
    indexed = set(kinds).intersection(SEARCHABLE_SOURCES).difference(rollups)
    unmeasured, needs_build = False, False
    if request.kind == "message" or request.sender_ids:
        selects: list[sa.Select[Any]] = [_messages(read, request)]
    else:
        unmeasured = bool(request.exact_terms and set(kinds).difference(rollups, indexed))
        if unmeasured and not (rollups or indexed):
            raise RetrievalUnavailableError("exact_term_scope_unavailable")
        needs_build = bool(rollups) and set(kinds) == set(rollups) and (
            bool(request.exact_terms) or all("build_id" in METADATA.tables[k].c for k in kinds))
        selects = [_kind_statement(read, kind, request)
                   for kind in (rollups if request.exact_terms else kinds)]
        if request.exact_terms and (words := sorted(indexed - {"graph_exchange"})):
            ceiling = read._time.event_ceiling
            clock = None if ceiling is None or "media_item" not in words else (
                clock_search(read.unit, ceiling, sources=("media_item",)))
            selects.append(sa.select(s.graph_id).select_from(
                GRAPH_SEARCH if clock is None else clock.joined()).where(
                *_indexed(read, request), s.table_name.in_(words),
                _literal(s.text if clock is None else clock.text, request.exact_terms)))
        if request.exact_terms and "graph_exchange" in indexed:
            selects.append(_exchange_citations(read, request))
    if needs_build and await read._conn.scalar(sa.select(current_build_id())) is None:
        raise RetrievalUnavailableError("rollup_build_unavailable")
    matches = sa.union_all(*selects).subquery().c[0]
    found = await find(read, sa.select(matches).order_by(matches), None, phase="exact_scan")
    return replace(found, values=tuple(sorted(found.values, key=_priority)),
                   stop=GraphStop("range", "candidates") if unmeasured else found.stop)


async def time_matches(
    read: SqlGraphRead, request: RetrievalAnchors, limit: int,
) -> GraphReadResult[GraphRow]:
    """What is remembered of the window without words to match, its kinds by turns."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    found = await find(read, _of_time(read, request), limit, phase="time_scan")
    # The sources of a kind take turns, and then the kinds do.
    by_source = _by_turns(found.values, lambda row: row.source)
    return found.carrying(tuple(_by_turns(by_source, lambda row: row.kind)))


def _of_time(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    """The keys of the window, the newest first, each source with places for itself."""
    s = GRAPH_SEARCH.c
    window, end = read._time.seed_window, read._time.seed_end
    scope = read._audience.scope if read._audience is not None else None
    if window is None or end is None or scope is None or scope.search_rooms is None:
        raise RetrievalUnavailableError("search_window_unavailable")
    # A plan has a day of its own; a stay or a talk may have begun before the window or outlast it.
    # ponytail: no index holds these days, so the unit's claims and exchanges are read once (4 ms
    # for 10,000 claims); one is due when a unit holds some hundred thousand.
    lasting = (_kind_statement(read, kind, request)
               for kind in ("claim", "graph_exchange", *sorted(EPISODE_SOURCES)))
    keys = sa.union(sa.select(s.graph_id).where(*_indexed(read, request)), *lasting)
    at = sa.case((s.valid_from.between(window.since, window.until), s.valid_from),
                 else_=sa.func.least(sa.func.coalesce(s.occurred_at, s.asserted_at), end))
    return sa.select(s.graph_id, s.table_name.label("group")).where(
        *_indexed(read, request, outside=True), s.graph_id.in_(keys),
    ).order_by(at.desc(), s.graph_id)


def _kind_statement(read: SqlGraphRead, kind: str, request: RetrievalAnchors) -> sa.Select[Any]:
    table = METADATA.tables[kind]
    c = table.c
    key = c.graph_id if "graph_id" in c else c.id
    event = sa.func.coalesce(c.occurred_at, c.asserted_at)
    if "valid_from_ms" in c:
        lower, upper = (sa.func.to_timestamp(c[key] / 1000.0)
                        for key in ("valid_from_ms", "valid_to_ms"))
    elif "started_ts" in c:
        lower, upper = (sa.func.to_timestamp(c[key] / 1000.0)
                        for key in ("started_ts", "ended_ts"))
    elif "first_ts" in c:
        lower, upper = (sa.func.to_timestamp(c[key] / 1000.0) for key in ("first_ts", "last_ts"))
    else:
        lower, upper = event, event
    start = read._time.seed_window.since if read._time.seed_window else None
    end = read._time.seed_end
    ceiling = read._time.event_ceiling
    joined, held = place_at(table, ceiling) if kind == "presence_derived_places" else (table, {})
    begins = sa.func.coalesce(held.get("valid_from", c.valid_from), lower)
    ends: sa.ColumnElement[Any] = sa.func.coalesce(held.get("valid_to", c.valid_to), upper)
    if kind == "graph_exchange":
        begins, ends = lower, upper
    within = sa.and_(begins <= end, ends >= start)
    if kind == "claim" and not request.by_time:
        # Without a time of its own, a search finds a plan from when it was told.
        within = sa.and_(sa.func.least(c.valid_from, event) <= end, ends >= start)
    elif kind == "claim":
        # A time finds a plan told in it or for it, never one between its telling and its day.
        ends = sa.func.coalesce(c.valid_to, c.valid_from, event)
        ahead = read._time.seed_window.until if read._time.seed_window else None
        within = sa.or_(event.between(start, end), sa.and_(begins <= ahead, ends >= start))
    statement = sa.select(key).where(
        *readable(table, read.unit, read._clearance), c.state.not_in(GONE),
        key.is_not(None), within,
    )
    if joined is not table:
        statement = statement.select_from(joined)
    if ceiling is not None:
        # An episode open at the clock is shown as it stood then, so it is listed by its start.
        statement = statement.where((lower if kind in EPISODE_SOURCES else upper) <= ceiling)
    if request.person_ids:
        people = c.persons if "persons" in c else c.identities
        explicit = people.overlap(list(request.person_ids))
        if "subject_id" in c:
            explicit = sa.or_(explicit, c.subject_id.in_(request.person_ids))
        if "person_id" in c:
            explicit = sa.or_(explicit, c.person_id.in_(request.person_ids))
        if "person_a" in c:
            explicit = sa.or_(explicit, c.person_a.in_(request.person_ids),
                              c.person_b.in_(request.person_ids))
        statement = statement.where(explicit)
    if request.exact_terms and ceiling is not None and kind in EPISODE_SOURCES:
        joined, held = join_held_episode(kind, table, table, ceiling)
        image = content_image(kind, table, read.unit, ceiling, held)
        fields_at_clock = sa.func.jsonb_each_text(image).table_valued("key", "value")
        return statement.select_from(joined).where(sa.exists(sa.select(1).where(
            fields_at_clock.c.key.in_(ROLLUP_CONTENT_FIELDS[kind]),
            _literal(fields_at_clock.c.value, request.exact_terms),
        )))
    if request.exact_terms:
        fields = tuple(held.get(field, c[field]) for field in ROLLUP_CONTENT_FIELDS[kind]
                       if field in c)
        if kind == "presence_stays":
            fields = (*fields, _stay_label(c, read.unit), _stay_kind(c, read.unit))
        statement = statement.where(sa.or_(*(
            _literal(sa.cast(field, sa.Text), request.exact_terms) for field in fields
        )))
    return statement


async def ranked_matches(
    read: SqlGraphRead, request: RetrievalAnchors, limit: int,
    *, model: str | None = None, embedding: list[float] | None = None, titles: bool = False,
    besides: tuple[str, ...] = (),
) -> GraphReadResult[GraphRow]:
    """The rows nearest to the query, by its words or by `embedding`, without `besides`. With
    `titles`, a claim also matches by what it is called and the value it states, and then ranks
    before a mere mention. Where there are too many rows, its words are looked for in the newest."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    if request.kind == "message" or request.sender_ids:
        return GraphReadResult("ok")
    s, places = GRAPH_SEARCH.c, min(limit, read._budget.candidates)
    asked, ceiling = _indexed(read, request), read._time.event_ceiling
    if model is not None and embedding is not None:
        distance = s.embedding.cosine_distance(embedding)
        stands = () if ceiling is None else (clock_search(read.unit, ceiling).stands,)
        return await find(read, sa.select(s.graph_id).where(
            *asked, s.embedding_model == model, distance <= _SEMANTIC_DISTANCE,
            s.graph_id.not_in(besides), *stands,
        ).order_by(distance, s.graph_id), places, phase="ranked_scan")
    scope = read._audience.scope if read._audience is not None else None
    async with asyncio.timeout_at(read._deadline):
        words = await lexical_ids(
            read._conn, read.unit, read._time, scope, request.query, titles=titles, only=asked,
            # What was worked out comes before the records it rests on.
            order=lambda found: (s.table_name.in_(sorted(ITEM_SOURCES)), found.c.named.desc()))
    found = await find(read, words.ids, places, phase="ranked_scan")
    return replace(found, stop=GraphStop("lexical", "breadth")) if words.exceeded else found


async def exchange_rows(read: SqlGraphRead, members: tuple[str, ...]) -> dict[str, GraphRow]:
    """Resolve only exchange citations of messages already admitted by the read."""
    if not members:
        return {}
    e, r = EDGE.c, REGISTRY.c
    statement = sa.select(e.dst_id, e.src_id).select_from(EDGE.join(
        REGISTRY, sa.and_(r.unit == e.unit, r.id == e.src_id),
    )).where(
        e.unit == read.unit, e.dst_id.in_(members), e.type == "cites", e.state == "live",
        r.table_name == "graph_exchange", r.state == "live",
    )
    if read.follows_links and read._time.event_ceiling is not None:
        # An answer at a past clock keeps a message that joined its talk only later.
        statement = statement.where(e.asserted_at <= read._time.event_ceiling)
    async with asyncio.timeout_at(read._deadline):
        links = dict((await read._conn.execute(statement)).tuples().all())
    talks = whole(await find(read, tuple(dict.fromkeys(links.values())), None))
    available = {row.graph_id: row for row in talks if read._time.admits_seed(row.event_time)}
    return {member: available[key] for member, key in links.items() if key in available}


async def claim_seeds(read: SqlGraphRead, subjects: tuple[str, ...], limit: int) -> Candidates:
    """The claims about `subjects`, each share of them within its own places."""
    if not subjects:
        return Candidates()
    places = {share: max(1, int(limit * part)) for share, (_, part) in CLAIM_SHARES.items()}
    found = await find(read, _claims_about(read, subjects), max(places.values()),
                       keep=lambda row: row.state in ("live", "awaiting_weighing"))
    whole(found)
    return Candidates(
        tuple(row.graph_id for share in places for row in found.of(share, places[share])),
        cut=frozenset(share for share in places if len(found.of(share)) > places[share]))


def _claims_about(read: SqlGraphRead, subjects: tuple[str, ...]) -> sa.Select[Any]:
    """Each share's claims, the newest by turns, so no subject or part crowds out another."""
    c, e = CLAIM.c, EDGE.c
    shares = {part: share for share, (parts, _) in CLAIM_SHARES.items() for part in parts}
    turn = sa.func.row_number().over(
        partition_by=(e.dst_id, c.part), order_by=(c.asserted_at.desc(), c.id))
    about = sa.select(
        c.id, c.asserted_at, sa.case(shares, value=c.part).label("group"),
        array([e.id]).label("link"),
        # A fact holds however old it is: it comes round twice as often as newer habits.
        (turn * sa.case((c.part == "fact", 1), else_=2)).label("turn"),
    ).select_from(EDGE.join(CLAIM, sa.and_(c.unit == e.unit, c.id == e.src_id))).where(
        *readable(CLAIM, read.unit, read._clearance),
        e.unit == read.unit, e.dst_id.in_(subjects), e.type == "about", e.state == "live",
        not_about_sighting(e), c.state.in_(("live", "awaiting_weighing")),
        c.part.in_(tuple(shares)),
        # Only what is about a room says where its conversation stands, so only that is shown.
        sa.or_(c.part != "situation", e.dst_id.in_(sa.select(ENTITY.c.id).where(
            ENTITY.c.unit == read.unit, ENTITY.c.pointer_kind == "room"))),
        sa.func.coalesce(c.occurred_at, c.asserted_at) <= read._time.seed_end,
    ).subquery().c
    return sa.select(
        about.id, about.group, about.link, of_table(CLAIM)).order_by(
        about.turn, about.asserted_at.desc(), about.id)
