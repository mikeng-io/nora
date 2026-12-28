"""Candidate scans for literal coverage and ranked graph search."""

import asyncio
import re
from collections import Counter, defaultdict
from collections.abc import AsyncGenerator
from contextlib import aclosing
from itertools import islice
from time import monotonic
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by

from nora.infra.sql.audit import _latest_edit
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES, METADATA
from nora.memory.adapters.query_engine_clock import clock_search, join_held_episode
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_held import place_at
from nora.memory.adapters.query_engine_rows import _stay_kind, _stay_label, content_image
from nora.memory.adapters.query_engine_search import (
    _newest_lexical_scope,
    _search_scope,
    called_text,
)
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS, GraphRow
from nora.memory.domain.registration import (
    EPISODE_SOURCES,
    ROLLUP_CONTENT_FIELDS,
    SEARCHABLE_SOURCES,
)
from nora.memory.domain.retrieval import (
    CLAIM_SHARES,
    DEFAULT_EXACT_SEARCH_SOURCES,
    SEARCH_KINDS,
    Candidates,
    ClaimShare,
    RetrievalAnchors,
    RetrievalUnavailableError,
)

_BATCH_SIZE = 64
# A weak vector neighbour should never turn a literal zero into a claimed answer.
_SEMANTIC_DISTANCE = 0.30
_LEXICAL_SIMILARITY = 0.45
#: Letters of the scripts that part their words, and those of the scripts that write them in a row.
_PARTED = "0-9a-zµß-ʯͰ-ԯ"
_IN_A_ROW = re.compile("[぀-ヿ㐀-䶿一-鿿豈-﫿฀-໿က-႟ក-៿\U00020000-\U000323af]")
_INACTIVE = ("hidden", "retired", "superseded", "merged", "tombstoned")


def _literal(column: Any, terms: tuple[str, ...]) -> sa.ColumnElement[bool]:
    values = sa.bindparam(None, [term.lower() for term in terms], type_=ARRAY(sa.Text))
    term = sa.func.unnest(values).column_valued("exact_term")
    return sa.exists(sa.select(1).where(sa.func.strpos(sa.func.lower(column), term) > 0))


def _indexed(
    read: SqlGraphRead, request: RetrievalAnchors, *, outside: bool = False,
) -> sa.Select[Any]:
    s = GRAPH_SEARCH.c
    scope = read._audience.scope if read._audience is not None else None
    query = sa.select(s.graph_id).where(
        *_search_scope(read.unit, read._time, scope, outside=outside),
        s.table_name != "messages",
        s.state.not_in(_INACTIVE),
    )
    if request.kind is not None:
        query = query.where(s.table_name.in_(SEARCH_KINDS[request.kind]))
    if request.person_ids:
        query = query.where(s.identities.overlap(list(request.person_ids)))
    return query


def _messages(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    m, d = MESSAGES.c, MESSAGE_DELETE.c
    window, end = read._time.seed_window, read._time.seed_end
    if window is None or end is None:
        raise RetrievalUnavailableError("search_window_unavailable")
    start_ms, end_ms = int(window.since.timestamp() * 1000), int(end.timestamp() * 1000)
    ceiling = read._time.event_ceiling
    latest = _latest_edit(edits_before=int(ceiling.timestamp() * 1000) if ceiling else None)
    has_edit = latest.c.ts.is_not(None)
    safe_edit = sa.and_(
        latest.c.exposure == m.exposure,
        latest.c.lineage == m.lineage,
    )
    body = sa.case((has_edit, latest.c.body), else_=m.body)
    statement = sa.select(m.graph_id).select_from(MESSAGES.outerjoin(latest, sa.true())).where(
        m.unit == read.unit, m.ts.between(start_ms, end_ms),
        m.graph_id.is_not(None), m.hidden_at.is_(None), graph_visible(MESSAGES),
        sa.or_(~has_edit, safe_edit),
        sa.or_(m.is_nora == 0, m.delivery_status == "sent"),
        ~sa.exists(sa.select(d.id).where(
            d.message_id == m.id, d.ts <= end_ms, graph_visible(MESSAGE_DELETE),
        )),
    )
    scope = read._audience.scope if read._audience is not None else None
    if scope is not None and scope.search_rooms is not None:
        statement = statement.where(m.origin_room.in_(scope.search_rooms))
    if read._audience is not None:
        statement = statement.where(m.origin_room.in_(sorted(read._audience.aliases)))
    if request.person_ids:
        statement = statement.where(m.identities.overlap(list(request.person_ids)))
    if request.sender_ids:
        statement = statement.where(m.identities.overlap(list(request.sender_ids)))
    if request.exact_terms:
        statement = statement.where(_literal(body, request.exact_terms))
    return statement


def _exchange_citations(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    """Exchanges whose in-scope member messages hold an exact term."""
    e, x = EDGE.c, GRAPH_EXCHANGE.c
    matched = _messages(read, request).subquery("exchange_exact_messages")
    statement = sa.select(e.src_id).select_from(
        EDGE.join(matched, e.dst_id == matched.c.graph_id).join(
            GRAPH_EXCHANGE, sa.and_(x.graph_id == e.src_id, x.unit == e.unit),
        ),
    ).where(
        e.unit == read.unit, e.type == "cites", e.state == "live", graph_visible(EDGE),
        x.state == "live",
    )
    ceiling = read._time.event_ceiling
    if ceiling is not None:
        statement = statement.where(sa.func.coalesce(e.occurred_at, e.asserted_at) <= ceiling)
    return statement.distinct()


async def _admitted(
    read: SqlGraphRead, ids: tuple[str, ...],
) -> tuple[tuple[GraphRow, ...], bool]:
    admitted = await read._read_structure(ids)
    unavailable = {
        key for key, (_, image, _) in admitted.items() if image.get("aggregate_unavailable")
    }
    rows = tuple(
        row for row in read._structural_rows(admitted).values()
        if row.state not in _INACTIVE and not row.deleted_source
        and row.graph_id not in unavailable
    )
    return rows, bool(unavailable)


async def _stream(
    read: SqlGraphRead, statement: sa.Select[Any] | sa.CompoundSelect[Any],
) -> AsyncGenerator[tuple[str, ...]]:
    async with read._conn.stream_scalars(statement) as rows:
        async for batch in rows.partitions(min(_BATCH_SIZE, read._budget.rows)):
            yield tuple(batch)


def _priority(row: GraphRow) -> tuple[int, float, str]:
    order = {"claim": 0, "entity": 1, "aggregate": 2, "intention": 3, "item": 4}
    recency = -row.event_time.timestamp() if row.event_time else 0
    return order.get(row.kind, 5), recency, row.graph_id


async def exact_matches(
    read: SqlGraphRead, request: RetrievalAnchors, limit: int,
) -> tuple[tuple[GraphRow, ...], int, bool, bool]:
    if read._time.system_at is not None or read._time.seed_window is None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    needs_build = False
    s = GRAPH_SEARCH.c
    messages_only = request.kind == "message" or bool(request.sender_ids)
    kinds = SEARCH_KINDS[request.kind] if request.kind is not None else DEFAULT_EXACT_SEARCH_SOURCES
    rollups = tuple(kind for kind in kinds if kind in ROLLUP_CONTENT_FIELDS)
    indexed_kinds = set(kinds).intersection(SEARCHABLE_SOURCES).difference(rollups)
    unmeasured = bool(
        request.exact_terms and not messages_only
        and set(kinds).difference(rollups, indexed_kinds)
    )
    if unmeasured and not (rollups or indexed_kinds):
        raise RetrievalUnavailableError("exact_term_scope_unavailable")
    full_text_exchanges = bool(
        request.exact_terms and not messages_only and "graph_exchange" in indexed_kinds
    )
    indexed_exact_kinds = (
        indexed_kinds - {"graph_exchange"} if full_text_exchanges else indexed_kinds
    )
    indexed = _indexed(read, request)
    if request.exact_terms and indexed_exact_kinds:
        ceiling = read._time.event_ceiling
        clock = None if ceiling is None or "media_item" not in indexed_exact_kinds else (
            clock_search(read.unit, ceiling, sources=("media_item",))
        )
        indexed = indexed.where(
            _literal(s.text if clock is None else clock.text, request.exact_terms),
            s.table_name.in_(sorted(indexed_exact_kinds)),
        )
        if clock is not None:
            indexed = indexed.select_from(clock.joined())
    statement: sa.Select[Any] | sa.CompoundSelect[Any]
    if messages_only:
        statement = _messages(read, request)
    else:
        needs_build = (
            bool(rollups) and set(kinds) == set(rollups)
            and (
                bool(request.exact_terms) or all("build_id" in METADATA.tables[k].c for k in kinds)
            )
        )
        if request.exact_terms:
            selects = [_kind_statement(read, kind, request) for kind in rollups]
            if indexed_exact_kinds:
                selects.append(indexed)
            if full_text_exchanges:
                selects.append(_exchange_citations(read, request))
        else:
            selects = [_kind_statement(read, kind, request) for kind in kinds]
        statement = selects[0] if len(selects) == 1 else sa.union_all(*selects)
    kept: list[GraphRow] = []
    count = 0
    scanned = 0
    unavailable = False
    started = monotonic()
    # Leave a quarter of the session budget for loading the selected rows.
    scan = asyncio.timeout_at(read._deadline - read._budget.seconds / 4)
    try:
        async with scan:
            if needs_build and await read._conn.scalar(sa.select(current_build_id())) is None:
                raise RetrievalUnavailableError("rollup_build_unavailable")
            async for keys in _stream(read, statement.limit(LEXICAL_SCOPE_ROWS + 1)):
                remaining = LEXICAL_SCOPE_ROWS - scanned
                scanned += len(keys)
                rows, missing = await _admitted(read, keys[:remaining])
                unavailable |= missing
                count += len(rows)
                kept = sorted((*kept, *rows), key=_priority)[:limit]
                if scanned > LEXICAL_SCOPE_ROWS:
                    return tuple(kept), count, False, unavailable
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        cause = statement_failure("exact_scan", exc, started, expired=scan.expired())
        raise RetrievalUnavailableError(cause) from exc
    return tuple(kept), count, not unmeasured, unavailable


async def time_matches(
    read: SqlGraphRead, request: RetrievalAnchors, limit: int,
) -> tuple[tuple[GraphRow, ...], int, bool, bool]:
    """What is remembered of the window without words to match, its kinds by turns; and how
    many rows were found, whether those are all, and whether one could not be read."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    held: defaultdict[str, list[GraphRow]] = defaultdict(list)
    unavailable = False
    started = monotonic()
    # Leave a quarter of the session budget for loading the selected rows.
    scan = asyncio.timeout_at(read._deadline - read._budget.seconds / 4)
    try:
        async with scan:
            keys, sources, crowded = (await read._conn.execute(_of_time(read, request))).one()
            place = {key: number for number, key in enumerate(keys or ())}
            waiting = {source: iter([key for key, its in zip(keys, sources, strict=True)
                                     if its == source]) for source in dict.fromkeys(sources or ())}
            size = min(_BATCH_SIZE, read._budget.rows)
            # A row that may not be read takes no place: its source gives the next one instead,
            # until it fills the list by itself and one more says that there are others.
            while page := [key for source, left in waiting.items()
                           for key in islice(left, limit + 1 - len(held[source]))]:
                for start in range(0, len(page), size):
                    rows, missing = await _admitted(read, tuple(page[start:start + size]))
                    unavailable |= missing
                    for row in rows:
                        held[row.source].append(row)
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        cause = statement_failure("time_scan", exc, started, expired=scan.expired())
        raise RetrievalUnavailableError(cause) from exc
    # The sources of a kind take turns, and then the kinds do.
    order = {row.graph_id: (turn, place[row.graph_id]) for rows in held.values()
             for turn, row in enumerate(sorted(rows, key=lambda row: place[row.graph_id]))}
    found = sorted((row for rows in held.values() for row in rows),
                   key=lambda row: order[row.graph_id])
    turns: Counter[str] = Counter()
    for row in found:
        order[row.graph_id] = (turns[row.kind], order[row.graph_id][0])
        turns[row.kind] += 1
    chosen = sorted(found, key=lambda row: order[row.graph_id][0])[:limit]
    return tuple(chosen), len(found), not crowded, unavailable


def _of_time(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    """One row: the keys newest first, their sources, and whether one read scans too few."""
    s = GRAPH_SEARCH.c
    window, end = read._time.seed_window, read._time.seed_end
    scope = read._audience.scope if read._audience is not None else None
    if window is None or end is None or scope is None or scope.search_rooms is None:
        raise RetrievalUnavailableError("search_window_unavailable")
    newest = _newest_lexical_scope(
        read.unit, read._time, scope, (s.graph_id,), limit=LEXICAL_SCOPE_ROWS + 1,
    ).cte("newest_of_time")
    # A plan has a day of its own; a stay or a talk may have begun before the window or outlast it.
    # ponytail: no index holds these days, so the unit's claims and exchanges are read once (4 ms
    # for 10,000 claims); one is due when a unit holds some hundred thousand.
    lasting = (_kind_statement(read, kind, request)
               for kind in ("claim", "graph_exchange", *sorted(EPISODE_SOURCES)))
    keys = sa.union(sa.select(newest.c.graph_id), *lasting)
    at = sa.case((s.valid_from.between(window.since, window.until), s.valid_from),
                 else_=sa.func.least(sa.func.coalesce(s.occurred_at, s.asserted_at), end))
    c = _indexed(read, request, outside=True).where(s.graph_id.in_(keys)).add_columns(
        s.table_name, at.label("at")).subquery().c
    return sa.select(
        sa.func.array_agg(aggregate_order_by(c.graph_id, c.at.desc(), c.graph_id)),
        sa.func.array_agg(aggregate_order_by(c.table_name, c.at.desc(), c.graph_id)),
        sa.select(sa.func.count() > LEXICAL_SCOPE_ROWS).select_from(newest).scalar_subquery(),
    )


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
        c.unit == read.unit, c.state.not_in(_INACTIVE), key.is_not(None), within,
    )
    if joined is not table:
        statement = statement.select_from(joined)
    if ceiling is not None:
        # An episode open at the clock is shown as it stood then, so it is listed by its start.
        statement = statement.where((lower if kind in EPISODE_SOURCES else upper) <= ceiling)
    if "build_id" in c:
        statement = statement.where(c.build_id == current_build_id())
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
) -> tuple[GraphRow, ...]:
    """The rows nearest to the query. With `titles`, a claim is also matched on what it is called
    and the value it states, and one matched so ranks before one whose note mentions the words."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    if request.kind == "message" or request.sender_ids:
        return ()
    s = GRAPH_SEARCH.c
    query = _indexed(read, request)
    ceiling = read._time.event_ceiling
    clock = None if ceiling is None else clock_search(read.unit, ceiling)
    if model is not None and embedding is not None:
        distance = s.embedding.cosine_distance(embedding)
        query = query.where(
            s.embedding_model == model, distance <= _SEMANTIC_DISTANCE,
            # A vector neighbour alone is insufficient support for a derived row.
            s.table_name.not_in(("claim", "entity", "intention")),
            *(() if clock is None else (clock.stands,)),
        ).order_by(distance, s.graph_id)
    else:
        rows_at = GRAPH_SEARCH if clock is None else clock.joined()
        text = s.text if clock is None else clock.text
        similarity = _nearness(request.query, text)
        named: sa.ColumnElement[Any] = sa.literal(0.0)
        if titles:
            rows_at = rows_at.outerjoin(CLAIM, sa.and_(
                s.table_name == "claim", CLAIM.c.unit == s.unit, CLAIM.c.id == s.graph_id))
            named = _nearness(request.query, called_text(ceiling))
            similarity = sa.func.greatest(similarity, named)
        query = query.select_from(rows_at).where(similarity >= _LEXICAL_SIMILARITY).order_by(
            sa.case((s.table_name == "claim", 0), (s.table_name == "entity", 1),
                    (s.table_name == "graph_exchange", 2), else_=3),
            (named >= _LEXICAL_SIMILARITY).desc(), similarity.desc(), s.graph_id,
        )
    async with asyncio.timeout_at(read._deadline):
        found: list[GraphRow] = []
        places = min(limit, read._budget.candidates)
        # A row that may not be read takes no place: the next nearest stands in for it.
        async with aclosing(_stream(read, query.limit(LEXICAL_SCOPE_ROWS))) as pages:
            async for keys in pages:
                rows = {row.graph_id: row for row in (await _admitted(read, keys))[0]}
                found.extend(rows[key] for key in keys if key in rows)
                if len(found) >= places:
                    break
        return tuple(found[:places])


def _nearness(query: str, text: sa.ColumnElement[str]) -> sa.ColumnElement[Any]:
    """How near `text` is to the query: a full match where it holds each of its words."""
    near = sa.func.word_similarity(query, text)
    if not (words := _standing_in_a_row(query)):
        return near
    held = sa.and_(*(sa.func.lower(text).regexp_match(word) for word in words))
    return sa.func.greatest(near, sa.case((held, 1.0), else_=0.0))


def _standing_in_a_row(query: str) -> tuple[str, ...]:
    """A pattern for each word that text without spaces between its words may hold."""
    # Such text is one long word to `word_similarity`. A word of letters that are parted
    # elsewhere is never found inside another one.
    words = query.lower().split()
    if len(words) != 1 and not _IN_A_ROW.search(query):
        return ()
    return tuple(
        f"(?<![{_PARTED}])" * bool(re.match(f"[{_PARTED}]", word)) + re.escape(word)
        + f"(?![{_PARTED}])" * bool(re.search(f"[{_PARTED}]$", word)) for word in words)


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
    ).limit(len(members) + 1)
    async with asyncio.timeout_at(read._deadline):
        links = dict((await read._conn.execute(statement)).tuples().all())
        rows, _ = await _admitted(read, tuple(dict.fromkeys(links.values())))
        available = {row.graph_id: row for row in rows if read._time.admits_seed(row.event_time)}
    return {member: available[key] for member, key in links.items() if key in available}


async def claim_seeds(read: SqlGraphRead, subjects: tuple[str, ...], limit: int) -> Candidates:
    """The claims about `subjects`, each share of them within its own places."""
    if not subjects:
        return Candidates()
    found: list[str] = []
    cut: set[ClaimShare] = set()
    size = min(_BATCH_SIZE, read._budget.rows)
    async with asyncio.timeout_at(read._deadline):
        about = await _claims_about(read, subjects)
        for share, (_, portion) in CLAIM_SHARES.items():
            places = max(1, int(limit * portion))
            held: list[str] = []
            ids = about.get(share, ())
            for start in range(0, len(ids), size):
                keys = tuple(ids[start:start + size])
                batch, _ = await _admitted(read, keys)
                states = {row.graph_id: row.state for row in batch}
                held.extend(key for key in keys
                            if states.get(key) in ("live", "awaiting_weighing"))
                if len(held) > places:
                    cut.add(share)
                    break
            found.extend(held[:places])
    return Candidates(tuple(found), cut=frozenset(cut))


async def _claims_about(
    read: SqlGraphRead, subjects: tuple[str, ...],
) -> dict[ClaimShare, list[str]]:
    """Each share's claims, the newest by turns, so no subject or part crowds out another."""
    c, e = CLAIM.c, EDGE.c
    about = sa.select(e.src_id, e.dst_id, e.dst_id.in_(sa.select(ENTITY.c.id).where(
        ENTITY.c.unit == read.unit, ENTITY.c.pointer_kind == "room",
    )).label("of_room")).where(
        e.unit == read.unit, e.dst_id.in_(subjects), e.type == "about",
        e.state == "live", graph_visible(EDGE), not_about_sighting(e),
    ).distinct().subquery()
    shares = {part: share for share, (parts, _) in CLAIM_SHARES.items() for part in parts}
    claim = sa.select(c.id, c.part, c.asserted_at).where(
        c.unit == read.unit, c.id == about.c.src_id, c.state.in_(("live", "awaiting_weighing")),
        c.part.in_(tuple(shares)),
        # Only what is about a room says where its conversation stands, so only that is shown.
        sa.or_(c.part != "situation", about.c.of_room),
        sa.func.coalesce(c.occurred_at, c.asserted_at) <= read._time.seed_end,
        graph_visible(CLAIM),
    ).limit(1).lateral()
    turn = sa.func.row_number().over(
        partition_by=(about.c.dst_id, claim.c.part),
        order_by=(claim.c.asserted_at.desc(), claim.c.id),
    )
    # A fact holds however old it is: it comes round twice as often as newer habits.
    waits = turn * sa.case((claim.c.part == "fact", 1), else_=2)
    turns = sa.select(
        claim.c.id, claim.c.asserted_at, waits.label("turn"),
        sa.case(shares, value=claim.c.part).label("share"),
    ).select_from(about.join(claim, sa.true())).subquery()
    first = sa.select(
        turns.c.share, turns.c.id, turns.c.asserted_at, sa.func.min(turns.c.turn).label("turn"),
    ).group_by(turns.c.share, turns.c.id, turns.c.asserted_at).subquery()
    shares = await read._conn.execute(sa.select(
        first.c.share, sa.func.array_agg(aggregate_order_by(
            first.c.id, first.c.turn, first.c.asserted_at.desc(), first.c.id,
        )),
    ).group_by(first.c.share))
    return dict(shares.all())
