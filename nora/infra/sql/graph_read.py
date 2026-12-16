"""Enforce visibility in SQL at every seed and hop so ineligible nodes cannot occupy slots or
bridge scopes. Apply supplied question filters before limiting. The caller narrows kinds only on
seeds. Use iterative HNSW scans (pgvector 0.8) because pgvector filters candidates after
selection.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.memory_index import (
    EMBEDDED_KINDS,
    HUB_KINDS,
    PERSON_RELATIONS,
    PERSON_SCOPED_KINDS,
    PRESENCE_KINDS,
    SOCIAL_KINDS,
    ExactTerm,
    IndexedNode,
    IndexState,
    MemoryScope,
    Neighbour,
    Seed,
    exact_pattern,
    is_latin,
    place_named,
)
from nora.domain.memory_item import LOCATION_ATTRIBUTES
from nora.infra.sql.memory_index import embed_counts, index_status
from nora.infra.sql.schema import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_INDEXED_DIMENSIONS,
    MEMORY_EDGE,
    MEMORY_NODE,
    PROFILE_LINE,
)
from nora.infra.sql.transcript_history import WORD_SIMILARITY_MIN

__all__ = ["DENSE_CANDIDATES", "HNSW_EF_SEARCH", "HNSW_MAX_SCAN_TUPLES", "SqlMemoryIndex"]

#: The first stage's candidates, re-scored on the full 2048: the k at which no
#: bake-off query lost an item against an exact 2048 search.
DENSE_CANDIDATES = 50
#: Keep the scan list at least as large as DENSE_CANDIDATES because it caps each scan. Double it
#: to protect recall as the graph grows.
HNSW_EF_SEARCH = 100
#: Allow scans to exhaust the index because small scopes can have few visible neighbors among
#: global candidates.
HNSW_MAX_SCAN_TUPLES = 50_000

_TEXTS = pg.ARRAY(sa.Text)


def _array(values: Sequence[str] | frozenset[str]) -> Any:
    """One array parameter (`_among`'s reason: never one bind per value)."""
    return sa.cast(sa.bindparam(None, sorted(values), type_=_TEXTS), _TEXTS)


def _narrowed(n: Any, scope: MemoryScope) -> list[sa.ColumnElement[bool]]:
    """Return no additional predicate for an unrestricted question."""
    f = scope.only
    if f is None:
        return []
    out: list[sa.ColumnElement[bool]] = []
    if f.kinds:
        out.append(n.c.kind == sa.any_(_array(f.kinds)))
    if f.since_ms is not None:
        out.append(n.c.at_ms >= f.since_ms)
    if f.until_ms is not None:
        out.append(n.c.at_ms <= f.until_ms)
    if f.person is not None:
        if f.person not in scope.listed_here:
            return [sa.false()]
        e = MEMORY_EDGE.alias("pe")
        linked = sa.exists().where(
            e.c.src_kind == n.c.kind, e.c.src_id == n.c.source_id,
            e.c.rel.in_(PERSON_RELATIONS), e.c.dst_kind == "person",
            e.c.dst_id == f.person,
        )
        out.append(sa.or_(linked, n.c.persons.contains(_array([f.person]))))
        out.append(sa.or_(
            n.c.origin_room.is_(None),
            n.c.origin_room == sa.any_(_array(scope.rooms_listing(f.person))),
        ))
    return out


def _profile_location(p: Any) -> sa.ColumnElement[bool]:
    """Effective flag for old typed locations without rewriting append-only rows."""
    return sa.or_(p.location, p.fact_key == "residence", sa.and_(p.fact_key == "attribute",
        p.fact_value["name"].astext.in_(LOCATION_ATTRIBUTES)))


def _in_scope(n: Any, scope: MemoryScope) -> sa.ColumnElement[bool]:
    """Apply visibility and question filters together to each candidate."""
    excluded_ok = sa.or_(
        sa.func.cardinality(n.c.exclude_persons) == 0,
        sa.and_(
            sa.literal(not scope.exclude_strict),
            ~n.c.exclude_persons.overlap(_array(scope.people_here)),
        ),
    )
    source_subjects = PROFILE_LINE.c.strength["location_subjects"]
    return sa.and_(
        n.c.state == "live",
        n.c.kind.not_in(HUB_KINDS),
        sa.or_(n.c.kind != "profile_line", sa.and_(sa.literal(scope.profile_render),
            ~sa.exists().where(
                sa.cast(PROFILE_LINE.c.id, sa.Text) == n.c.source_id,
                _profile_location(PROFILE_LINE.c),
                ~sa.case((sa.func.cardinality(n.c.persons) > 0,
                          n.c.persons.contained_by(_array(scope.presence_persons))),
                         else_=sa.func.coalesce(sa.and_(
                             sa.func.jsonb_typeof(source_subjects) == "array",
                             source_subjects != sa.literal_column("'[]'::jsonb"),
                             source_subjects.contained_by(
                                 sa.func.to_jsonb(_array(scope.presence_persons))),
                         ), sa.false())),
            ))),
        sa.or_(
            n.c.unit == sa.any_(_array(scope.units)),
            n.c.origin_room == sa.any_(_array(scope.rooms)),
            sa.and_(
                n.c.unit.is_(None), n.c.origin_room.is_(None),
                n.c.kind.in_(PERSON_SCOPED_KINDS),
            ),
        ),
        n.c.persons.contained_by(_array(scope.listed_here)),
        excluded_ok,
        sa.or_(
            n.c.kind.not_in(PRESENCE_KINDS),
            n.c.persons.contained_by(_array(scope.presence_persons)),
        ),
        sa.or_(
            n.c.kind.not_in(SOCIAL_KINDS),
            ~n.c.persons.overlap(_array(scope.social_off)),
        ),
        *_narrowed(n, scope),
    )


def _leading(column: Any) -> Any:
    """Use literal dimensions because bind parameters prevent expression-index matching."""
    return sa.cast(
        sa.func.subvector(
            column, sa.literal_column("1"),
            sa.literal_column(str(EMBEDDING_INDEXED_DIMENSIONS)),
        ),
        HALFVEC(EMBEDDING_INDEXED_DIMENSIONS),
    )


def _vector(values: Sequence[float], width: int) -> Any:
    return sa.cast(sa.bindparam(None, list(values), type_=HALFVEC(width)), HALFVEC(width))


def _dense_statement(
    vector: Sequence[float], scope: MemoryScope, *, model: str, limit: int,
) -> sa.Select[Any]:
    """Build the two-stage dense query separately for query-plan inspection."""
    if len(vector) != EMBEDDING_DIMENSIONS:
        raise ValueError(f"a query vector of {len(vector)}, not {EMBEDDING_DIMENSIONS}")
    n = MEMORY_NODE.alias("n")
    near = _leading(n.c.embedding).cosine_distance(
        _vector(vector[:EMBEDDING_INDEXED_DIMENSIONS], EMBEDDING_INDEXED_DIMENSIONS))
    candidates = (
        sa.select(*_columns(n), n.c.embedding)
        .where(n.c.embedding_model == model, _in_scope(n, scope))
        .order_by(near)
        .limit(DENSE_CANDIDATES)
        .subquery("c")
    )
    score = (1 - candidates.c.embedding.cosine_distance(
        _vector(vector, EMBEDDING_DIMENSIONS))).label("score")
    return (
        sa.select(*[candidates.c[c.name] for c in _columns(n)], score)
        .order_by(score.desc(), candidates.c.at_ms.desc().nulls_last(),
                  candidates.c.kind, candidates.c.source_id)
        .limit(limit)
    )


def _like(term: str) -> str:
    """`%term%` with LIKE's own wildcards and escape character escaped."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _holds(text: Any, term: ExactTerm) -> sa.ColumnElement[bool]:
    """Use indexed matching because one unindexed term can force the entire OR into a scan."""
    if is_latin(term.text):
        op = "~" if term.cased else "~*"
        pattern = sa.bindparam(None, exact_pattern(term.text), type_=sa.Text)
        regex: sa.ColumnElement[bool] = text.op(op, is_comparison=True)(pattern)
        return regex
    like = sa.bindparam(None, _like(term.text), type_=sa.Text)
    held: sa.ColumnElement[bool] = text.like(like) if term.cased else text.ilike(like)
    return held


def _node(r: Any, scope: MemoryScope | None = None) -> IndexedNode:
    return IndexedNode(
        kind=r.kind, source_id=r.source_id, text=r.text or "", at_ms=r.at_ms,
        unit=r.unit, origin_room=r.origin_room, persons=tuple(r.persons or ()),
        exclude_persons=tuple(r.exclude_persons or ()), lineage=r.lineage,
        sha256=r.sha256, state=r.state, identity_fact=r.identity_fact,
        location=bool(r.location),
        location_subjects=tuple(r.location_subjects or ()),
        named_persons=scope.listed_here if scope is not None else frozenset(),
    )


def _columns(n: Any) -> list[Any]:
    p = PROFILE_LINE.c
    fact = (
        sa.select(sa.func.jsonb_build_object(
            "key", p.fact_key, "value", p.fact_value, "as_of", p.as_of, "mode", p.mode,
            "valid_from", p.valid_from, "valid_until", p.valid_until,
        ))
        .where(n.c.kind == "profile_line", p.id == sa.cast(sa.case(
                   (n.c.source_id.op("~")(
                       r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$"
                   ), n.c.source_id), else_=None,
               ), pg.UUID(as_uuid=False)),
               p.part == "facts", p.fact_key.is_not(None))
        .correlate(n).scalar_subquery().label("identity_fact")
    )
    return [
        n.c.kind, n.c.source_id, n.c.text, n.c.at_ms, n.c.unit, n.c.origin_room,
        n.c.persons, n.c.exclude_persons, n.c.lineage, n.c.sha256, n.c.state, fact,
        sa.exists().where(sa.cast(p.id, sa.Text) == n.c.source_id,
                          n.c.kind == "profile_line", _profile_location(p)).label("location"),
        sa.select(p.strength["location_subjects"]).where(
            sa.cast(p.id, sa.Text) == n.c.source_id,
            n.c.kind == "profile_line").correlate(n).scalar_subquery().label("location_subjects"),
    ]


class SqlMemoryIndex:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def seed(
        self, terms: Sequence[str], scope: MemoryScope, *, limit: int,
        unembedded_of: str | None = None,
    ) -> list[Seed]:
        wanted = [t for t in dict.fromkeys(t.strip() for t in terms) if t]
        if not wanted or limit <= 0:
            return []
        n = MEMORY_NODE.alias("n")
        t = sa.func.unnest(_array(wanted)).table_valued("term").render_derived(name="t")
        contains = sa.func.strpos(sa.func.lower(n.c.text), sa.func.lower(t.c.term)) > 0
        per_term = sa.func.greatest(
            sa.case((contains, 1.0), else_=0.0),
            sa.func.word_similarity(t.c.term, n.c.text),
        )
        score = (sa.func.sum(per_term) / len(wanted)).label("score")
        where = [sa.or_(contains, t.c.term.op("<%")(n.c.text)), _in_scope(n, scope)]
        if unembedded_of is not None:
            where += [
                n.c.kind.in_(EMBEDDED_KINDS),
                sa.or_(n.c.embedding.is_(None),
                       n.c.embedding_model.is_distinct_from(unembedded_of)),
            ]
        stmt = (
            sa.select(*_columns(n), score)
            .select_from(n.join(t, sa.true()))
            .where(*where)
            .group_by(n.c.id)
            .order_by(score.desc(), n.c.at_ms.desc().nulls_last(), n.c.id)
            .limit(limit)
        )
        async with self._engine.begin() as conn:
            await conn.execute(sa.text(
                f"SET LOCAL pg_trgm.word_similarity_threshold = {WORD_SIMILARITY_MIN}"
            ))
            rows = (await conn.execute(stmt)).all()
        return [Seed(_node(r, scope), float(r.score)) for r in rows]

    async def dense(
        self, vector: Sequence[float], scope: MemoryScope, *, model: str, limit: int,
    ) -> list[Seed]:
        if limit <= 0:
            return []
        stmt = _dense_statement(vector, scope, model=model, limit=limit)
        async with self._engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
            await conn.execute(sa.text(f"SET LOCAL hnsw.ef_search = {HNSW_EF_SEARCH}"))
            await conn.execute(sa.text(
                f"SET LOCAL hnsw.max_scan_tuples = {HNSW_MAX_SCAN_TUPLES}"
            ))
            rows = (await conn.execute(stmt)).all()
        return [Seed(_node(r, scope), float(r.score)) for r in rows]

    async def exact(
        self, terms: Sequence[ExactTerm], scope: MemoryScope, *, limit: int,
        vector: Sequence[float] | None = None, model: str | None = None,
    ) -> list[Seed]:
        wanted = [t for t in dict.fromkeys(
            ExactTerm(t.text.strip(), t.cased) for t in terms) if t.text]
        if not wanted or limit <= 0:
            return []
        n = MEMORY_NODE.alias("n")
        held = [_holds(n.c.text, t) for t in wanted]
        count = sum((sa.case((h, 1), else_=0) for h in held), sa.literal(0)).label("held")
        order: list[Any] = [count.desc()]
        near: Any = sa.null()
        if vector is not None and model is not None:
            near = sa.case(
                (n.c.embedding_model == model,
                 1 - n.c.embedding.cosine_distance(_vector(vector, EMBEDDING_DIMENSIONS))),
                else_=None,
            )
            order.append(near.desc().nulls_last())
        stmt = (
            sa.select(*_columns(n), count, near.label("near"))
            .where(sa.or_(*held), _in_scope(n, scope))
            .order_by(*order, n.c.at_ms.desc().nulls_last(), n.c.kind, n.c.source_id)
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [
            Seed(_node(r, scope), 1.0, None if r.near is None else float(r.near)) for r in rows
        ]

    async def about(
        self, person_id: str, scope: MemoryScope, *, limit: int,
    ) -> list[IndexedNode]:
        if limit <= 0 or person_id not in scope.listed_here:
            return []
        n = MEMORY_NODE.alias("n")
        e = MEMORY_EDGE
        stmt = (
            sa.select(*_columns(n))
            .select_from(n.join(e, sa.and_(
                e.c.src_kind == n.c.kind, e.c.src_id == n.c.source_id,
            )))
            .where(
                e.c.rel == "about", e.c.dst_kind == "person", e.c.dst_id == person_id,
                _in_scope(n, scope),
            )
            .order_by(n.c.at_ms.desc().nulls_last(), n.c.id)
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_node(r, scope) for r in rows]

    async def media(
        self, sha256s: Sequence[str], scope: MemoryScope, *, limit: int,
    ) -> list[IndexedNode]:
        wanted = sorted({s for s in sha256s if s})
        if not wanted or limit <= 0:
            return []
        n = MEMORY_NODE.alias("n")
        stmt = (
            sa.select(*_columns(n))
            .where(n.c.sha256.in_(wanted), _in_scope(n, scope))
            .order_by(n.c.at_ms.desc().nulls_last(), n.c.kind, n.c.source_id)
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_node(r, scope) for r in rows]

    async def places(self, query: str, *, limit: int) -> list[IndexedNode]:
        if not query.strip() or limit <= 0:
            return []
        n = MEMORY_NODE.alias("n")
        stmt = (
            sa.select(*_columns(n))
            .where(n.c.kind == "place", n.c.text != "")
            .order_by(n.c.source_id)
        )
        # ponytail: every named place hub is matched here, not in SQL (the question must hold the
        # name, the reverse of a seed); hundreds of them. A name index past many thousands.
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_node(r) for r in rows if place_named(r.text, query)][:limit]

    async def neighbours(
        self, frontier: Sequence[tuple[str, str]], scope: MemoryScope,
    ) -> list[Neighbour]:
        if not frontier:
            return []
        f = sa.func.unnest(
            sa.cast(sa.bindparam(None, [k for k, _ in frontier], type_=_TEXTS), _TEXTS),
            sa.cast(sa.bindparam(None, [i for _, i in frontier], type_=_TEXTS), _TEXTS),
        ).table_valued("kind", "sid").render_derived(name="f")
        e = MEMORY_EDGE
        out: list[Neighbour] = []
        async with self._engine.connect() as conn:
            for outgoing in (True, False):
                n = MEMORY_NODE.alias("n")
                near_kind, near_id = (e.c.src_kind, e.c.src_id) if outgoing else (
                    e.c.dst_kind, e.c.dst_id)
                far_kind, far_id = (e.c.dst_kind, e.c.dst_id) if outgoing else (
                    e.c.src_kind, e.c.src_id)
                stmt = (
                    sa.select(f.c.kind.label("via_kind"), f.c.sid.label("via_id"),
                              e.c.rel, *_columns(n))
                    .select_from(
                        f.join(e, sa.and_(near_kind == f.c.kind, near_id == f.c.sid))
                        # Kind and id both: an edge into a hidden or switched-out node reaches
                        # nothing.
                        .join(n, sa.and_(n.c.kind == far_kind, n.c.source_id == far_id))
                    )
                    # A hub carries no scope: it comes back only as a direct neighbour, and
                    # keeping it off the next frontier is the walk's rule.
                    .where(sa.or_(n.c.kind.in_(HUB_KINDS), _in_scope(n, scope)))
                    .order_by(f.c.kind, f.c.sid, e.c.rel, n.c.kind, n.c.source_id)
                )
                out += [
                    Neighbour(
                        via=(r.via_kind, r.via_id), rel=r.rel, outgoing=outgoing,
                        node=_node(r, scope),
                    )
                    for r in await conn.execute(stmt)
                ]
        return out

    async def index_state(
        self, *, model: str | None = None, scope: MemoryScope | None = None,
        fresh_seconds: float = 0.0,
    ) -> IndexState:
        async with self._engine.connect() as conn:
            s = await index_status(conn)
            if model is None:
                return IndexState(status=s.status, queue=s.queue)
            # ponytail: one count over the scope's nodes per search; a counter
            # row kept by the worker if it ever shows in a turn's latency.
            where = () if scope is None else (_in_scope(MEMORY_NODE, scope),)
            c = await embed_counts(conn, model, *where, fresh_seconds=fresh_seconds)
        return IndexState(
            status=s.status, queue=s.queue, embedded=c.embedded,
            unembedded=c.pending - c.given_up - c.empty, given_up=c.given_up,
            fresh=c.fresh,
        )
