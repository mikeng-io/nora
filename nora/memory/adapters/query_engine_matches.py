"""Candidate scans for literal coverage and ranked graph search."""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_EXCHANGE,
    GRAPH_SEARCH,
    REGISTRY,
)
from nora.infra.sql.engine import DRIVER_FAULTS
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.record_store import _latest_edit
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES, METADATA
from nora.memory.adapters.query_engine_clock import clock_search, join_held_episode
from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_held import place_at
from nora.memory.adapters.query_engine_rows import _stay_kind, _stay_label, content_image
from nora.memory.adapters.query_engine_search import (
    _search_scope,
    lexical_ranks,
    may_be_told,
    newest_scope,
)
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.query_engine_shown import reading_otherwise, shown_as_stored
from nora.memory.adapters.query_engine_told import lineage_now
from nora.memory.adapters.sighting_limits import not_about_sighting
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS, GraphRow, ShownWords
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
    ClaimShare,
    RetrievalAnchors,
    RetrievalUnavailableError,
)

_BATCH_SIZE = 64
# Measured on some 4,000 notes and talks: what a question means lies up to 0.49 from it, and
# what lies nearest to a question about nothing in them begins at 0.54.
_SEMANTIC_DISTANCE = 0.50
_INACTIVE = ("hidden", "retired", "superseded", "merged", "tombstoned")


def _literal(column: Any, terms: tuple[str, ...]) -> sa.ColumnElement[bool]:
    values = sa.bindparam(None, [term.lower() for term in terms], type_=ARRAY(sa.Text))
    term = sa.func.unnest(values).column_valued("exact_term")
    return sa.exists(sa.select(1).where(sa.func.strpos(sa.func.lower(column), term) > 0))


def _indexed(
    read: SqlGraphRead, request: RetrievalAnchors, *, outside: bool = False,
) -> sa.Select[Any]:
    s, scope = GRAPH_SEARCH.c, read.search_scope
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
        if scope.clearance is not None and scope.clearance.told:
            statement = statement.where(sa.or_(
                m.origin_room.in_(scope.clearance.rooms),
                may_be_told(scope, lineage_now(ceiling))))
    if read._audience is not None and request.this_room:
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
    scope = read._audience.scope if read._audience is not None else None
    if scope is not None and scope.clearance is not None and scope.clearance.told:
        statement = statement.where(sa.or_(
            x.origin_room.in_(scope.clearance.rooms), may_be_told(scope, x.lineage)))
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


@asynccontextmanager
async def _scan(read: SqlGraphRead, name: str) -> AsyncIterator[None]:
    """The time a search may look for its rows, and the one way it tells that it could not."""
    started = monotonic()
    await read.begin_scan()
    # Leave a quarter of the session budget for loading the selected rows.
    scan = asyncio.timeout_at(read.scan_deadline)
    try:
        async with scan:
            yield
    # A fault while the rows stream in comes as the driver's own.
    except (sa.exc.SQLAlchemyError, *DRIVER_FAULTS, TimeoutError) as exc:
        cause = statement_failure(name, exc, started, expired=scan.expired())
        raise RetrievalUnavailableError(cause) from exc


@dataclass(slots=True)
class _Told:
    rows: list[GraphRow] = field(default_factory=list)
    whole: bool = True  # everything that matched was asked about
    unavailable: bool = False


async def _told(
    read: SqlGraphRead, statement: sa.Select[Any] | sa.CompoundSelect[Any],
    places: int | None = None, *, by_source: bool = False, shown: ShownWords | None = None,
) -> _Told:
    """The rows of `statement` that may be told, in its order: all, or until `places` are full."""
    # A row that may not be told, or with `shown` is not shown whole, is left out before anything is
    # picked, counted or cut, so it neither pushes another out nor shows that it is there.
    # With `by_source` each source has the places for itself, and the second column names it.
    told, taken, scanned = _Told(), Counter[str](), 0
    async with read._conn.stream(statement.limit(LEXICAL_SCOPE_ROWS + 1)) as found:
        async for page in found.partitions(min(_BATCH_SIZE, read._budget.rows)):
            left = LEXICAL_SCOPE_ROWS - scanned
            scanned += len(page)
            sources = {row[0]: row[1] if by_source else "" for row in page[:left]}
            keys = tuple(key for key, source in sources.items()
                         if places is None or taken[source] < places)
            if shown is not None:
                whole = await shown_as_stored(read._conn, read.unit, keys, shown)
                keys = tuple(key for key in keys if key in whole)
            if keys:
                rows, missing = await _admitted(read, keys)
                told.unavailable |= missing
                by_id = {row.graph_id: row for row in rows}
                told.rows.extend(by_id[key] for key in keys if key in by_id)
                taken.update(sources[key] for key in by_id)
            told.whole = scanned <= LEXICAL_SCOPE_ROWS
            if not told.whole or (places is not None and not by_source and taken[""] >= places):
                break
    return told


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
    async with _scan(read, "exact_scan"):
        if needs_build and await read._conn.scalar(sa.select(current_build_id())) is None:
            raise RetrievalUnavailableError("rollup_build_unavailable")
        told = await _told(read, statement)
    kept = tuple(sorted(told.rows, key=_priority)[:limit])
    return kept, len(told.rows), not unmeasured and told.whole, told.unavailable


async def time_matches(
    read: SqlGraphRead, request: RetrievalAnchors, limit: int,
) -> tuple[tuple[GraphRow, ...], int, bool, bool]:
    """What is remembered of the window without words to match, its kinds by turns; and how
    many rows were found, whether those are all, and whether one could not be read."""
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    async with _scan(read, "time_scan"):
        # One more than the places tells that there are others.
        told = await _told(read, _of_time(read, request), limit + 1, by_source=True)
    # The sources of a kind take turns, and then the kinds do.
    by_source = _by_turns(told.rows, lambda row: row.source)
    chosen = _by_turns(by_source, lambda row: row.kind)[:limit]
    return tuple(chosen), len(told.rows), told.whole, told.unavailable


def _of_time(read: SqlGraphRead, request: RetrievalAnchors) -> sa.Select[Any]:
    """The keys of the window, the newest first, and the source of each."""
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
    keys = sa.union(_indexed(read, request), *lasting)
    at = sa.case((s.valid_from.between(window.since, window.until), s.valid_from),
                 else_=sa.func.least(sa.func.coalesce(s.occurred_at, s.asserted_at), end))
    return _indexed(read, request, outside=True).where(s.graph_id.in_(keys)).add_columns(
        s.table_name).order_by(at.desc(), s.graph_id)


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
    besides: tuple[str, ...] = (), where: tuple[sa.ColumnElement[bool], ...] = (),
    shown: ShownWords | None = None,
) -> tuple[tuple[GraphRow, ...], bool]:
    """The rows nearest to the query, by its words or by `embedding`, without `besides`, and whether
    the words were looked for in all rows, not in the newest alone. With `titles`, what a claim is
    called and the value it states count too, and before a mere mention."""
    # With `shown`, a row is found by the words it is shown with alone, and by its meaning only
    # where those are all it says.
    if read._time.system_at is not None:
        raise RetrievalUnavailableError("history_search_index_unavailable")
    if request.kind == "message" or request.sender_ids:
        return (), True
    s, complete = GRAPH_SEARCH.c, True
    query = _indexed(read, request).where(*where)
    ceiling = read._time.event_ceiling
    clock = None if ceiling is None else clock_search(read.unit, ceiling)
    if model is not None and embedding is not None:
        distance = s.embedding.cosine_distance(embedding)
        query = query.where(
            s.embedding_model == model, distance <= _SEMANTIC_DISTANCE,
            s.graph_id.not_in(besides),
            *(() if clock is None else (clock.stands,)),
        ).order_by(distance, s.graph_id)
    else:
        scope = read.search_scope
        async with _scan(read, "ranked_scan"):
            keys, complete = await newest_scope(read._conn, query, scope)
        otherwise = None
        if shown is not None:
            rooms = (scope.search_rooms if scope is not None else None) or frozenset()
            async with _scan(read, "shown_scan"):
                otherwise = await reading_otherwise(
                    read._conn, read.unit, rooms | {""}, request.query, keys, shown,
                    titles=titles)
        found = lexical_ranks(
            read.unit, read._time, scope, request.query, scope=keys, clock=clock, titles=titles,
            shown=otherwise,
        ).rows
        # What was worked out comes before the records it rests on.
        query = sa.select(s.graph_id).join(found, found.c.graph_id == s.graph_id).where(
            s.unit == read.unit).order_by(
            s.table_name.in_(sorted(ITEM_SOURCES)), found.c.named.desc(), found.c.score.desc(),
            s.graph_id)
    async with _scan(read, "ranked_scan"):
        told = await _told(read, query, min(limit, read._budget.candidates),
                           shown=shown if embedding is not None else None)
    return tuple(told.rows[:limit]), complete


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
    if read.follows_links and read._time.event_ceiling is not None:
        # An answer at a past clock keeps a message that joined its talk only later.
        statement = statement.where(e.asserted_at <= read._time.event_ceiling)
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
    shares = {part: share for share, (parts, _) in CLAIM_SHARES.items() for part in parts}
    # Talks and trips are about somebody far more often than claims are, and whether a row was
    # taken back is a query of its own: only what is chosen here is asked about.
    chosen = sa.select(
        e.id.label("edge"), e.unit, e.dst_id, c.id, c.part, c.asserted_at,
    ).select_from(EDGE.join(CLAIM, sa.and_(c.unit == e.unit, c.id == e.src_id))).where(
        e.unit == read.unit, e.dst_id.in_(subjects), e.type == "about", e.state == "live",
        not_about_sighting(e), c.state.in_(("live", "awaiting_weighing")),
        c.part.in_(tuple(shares)),
        # Only what is about a room says where its conversation stands, so only that is shown.
        sa.or_(c.part != "situation", e.dst_id.in_(sa.select(ENTITY.c.id).where(
            ENTITY.c.unit == read.unit, ENTITY.c.pointer_kind == "room"))),
        sa.func.coalesce(c.occurred_at, c.asserted_at) <= read._time.seed_end,
    ).cte("chosen").prefix_with("MATERIALIZED")
    claim = sa.select(chosen.c.id, chosen.c.part, chosen.c.asserted_at, chosen.c.dst_id).where(*(
        ~sa.func.nora_graph_revoked(chosen.c.unit, chosen.c[key], table.name, chosen.c[key])
        for table, key in ((EDGE, "edge"), (CLAIM, "id"))
    )).distinct().subquery()
    turn = sa.func.row_number().over(
        partition_by=(claim.c.dst_id, claim.c.part),
        order_by=(claim.c.asserted_at.desc(), claim.c.id),
    )
    # A fact holds however old it is: it comes round twice as often as newer habits.
    waits = turn * sa.case((claim.c.part == "fact", 1), else_=2)
    turns = sa.select(
        claim.c.id, claim.c.asserted_at, waits.label("turn"),
        sa.case(shares, value=claim.c.part).label("share"),
    ).subquery()
    first = sa.select(
        turns.c.share, turns.c.id, turns.c.asserted_at, sa.func.min(turns.c.turn).label("turn"),
    ).group_by(turns.c.share, turns.c.id, turns.c.asserted_at).subquery()
    shares = await read._conn.execute(sa.select(
        first.c.share, sa.func.array_agg(aggregate_order_by(
            first.c.id, first.c.turn, first.c.asserted_at.desc(), first.c.id,
        )),
    ).group_by(first.c.share))
    return dict(shares.all())
