"""The Cognitive Graph search index in an eval sandbox, with real vectors.

A snapshot-seeded sandbox restores no derived `graph_search` rows
(`nora.infra.sql.history.NOT_RESTORED`), and the subject's `graph_search`
reads that index through the graph retrieval surface. Building the legacy
`memory_node` index would therefore seed one index while the subject reads
another. After seeding and before the drive this module:

1. rebuilds `graph_search` with production's own projection,
   `nora.memory.adapters.graph_search.rebuild_graph_search`;
2. adopts the embedding worker's result from the read-only source wherever
   the embedded input is identical. `graph_search` embeds text only
   (`embed_input = 'text'`, migration `0175_graph_search`), so identity is
   the exact indexed text, never a row id; and
3. reads coverage back fail-closed. Below `COVERAGE_FLOOR` of the source's
   coverage the draw is refused: an ERROR, never graded.

`IndexCache` keeps the first build's `IndexImage` — the full `graph_search`
contents, vectors rendered as text — for draws seeding the same graph. Its
key includes the caller's key, the source and model, the digest of the
searchable rows the sandbox's own sources project, and the digest of the
source worker state adoption would copy. A reuse must equal a build exactly:
after an image is applied, the rows actually written are read back inside
the same transaction and must equal the cached image in full, and their
`(graph_id, unit, text)` keys must equal both the sandbox's current source
projection and the projection recorded at the build, or the draw is refused.
There is no node-id sequence, projection queue or `memory_index_state` in
`graph_search`; those legacy elements have no counterpart here.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Hashable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.ext.asyncio import AsyncConnection

from nora import memory as memory_area
from nora.infra.embedder import EmbedderUnavailableError, LlamaEmbedder, fingerprint, model_file
from nora.infra.sql import create_readonly_sql_engine, create_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, GRAPH_SEARCH_PLANES, REGISTRY
from nora.infra.sql.embed_schedule import EMBED_MAX_ATTEMPTS
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationsUnavailableError,
    capture_restore_revocations,
    install_revocations_in,
    restore_mark_in,
)
from nora.infra.sql.graph_search_embed import not_revoked
from nora.infra.sql.schema import EMBEDDING_DIMENSIONS
from nora.subject.eval_evidence import current
from nora.subject.sandbox_restore import require_revocation_authority

__all__ = [
    "COVERAGE_FLOOR",
    "EMBEDDER_FROM_HOST",
    "Coverage",
    "GraphIndexRefusedError",
    "IndexCache",
    "IndexImage",
    "SandboxIndex",
    "check_served_model",
    "image_digest",
    "index_image",
    "index_sandbox",
    "refuse_low_coverage",
    "source_coverage",
]

EMBEDDER_FROM_HOST = "http://127.0.0.1:8092"
COVERAGE_FLOOR = 0.95
_ADOPTION_BATCH = 500


class GraphIndexRefusedError(RuntimeError):
    """The graph surface cannot be measured on this source or sandbox."""


@dataclass(frozen=True, slots=True)
class Coverage:
    """`graph_search` rows owing or holding a vector of one model."""

    embedded: int
    owed: int
    given_up: int

    @property
    def ratio(self) -> float:
        """Of the rows the worker owes a vector, the share holding one."""
        total = self.embedded + self.owed
        return 1.0 if total == 0 else self.embedded / total

    def line(self) -> str:
        return (
            f"{self.embedded} with a vector, {self.owed} owed "
            f"({self.given_up} given up): coverage {self.ratio:.3f}"
        )


@dataclass(frozen=True, slots=True)
class SandboxIndex:
    """What `index_sandbox` built, for the per-sandbox read-back line."""

    coverage: Coverage
    source: Coverage
    seconds: float
    reused: bool = False

    def line(self) -> str:
        how = "reused" if self.reused else "built"
        return (
            f"graph search index: {self.coverage.line()} "
            f"(source {self.source.ratio:.3f}), {how} in {self.seconds:.1f}s"
        )


#: `(graph_id, unit, text, vector-as-text, embedding_model, embedded_at,
#: embed_attempts, embed_error, embed_input)`, ordered by `(unit, graph_id)`.
IndexRow = tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class IndexImage:
    """The whole derived `graph_search` table as one deterministic image."""

    rows: tuple[IndexRow, ...]


@dataclass(frozen=True, slots=True)
class _Built:
    image: IndexImage
    #: Exact text and scope projection the first build indexed.
    expected: tuple[tuple[object, ...], ...]


@dataclass
class IndexCache:
    """Built graph indexes, by key, most recent `size` kept."""

    size: int = 4
    _entries: OrderedDict[Hashable, _Built] = field(default_factory=OrderedDict)
    _revocations: dict[str, RestoreRevocations] = field(default_factory=dict)

    def get(self, key: Hashable) -> _Built | None:
        built = self._entries.get(key)
        if built is not None:
            self._entries.move_to_end(key)
        return built

    def put(self, key: Hashable, built: _Built) -> None:
        self._entries[key] = built
        self._entries.move_to_end(key)
        while len(self._entries) > self.size:
            self._entries.popitem(last=False)

    async def acquire_revocations(self, source: str) -> RestoreRevocations:
        previous = self._revocations.get(source)
        try:
            overlay = await capture_restore_revocations(source, previous)
        except RevocationsUnavailableError:
            self._entries.clear()
            raise
        if previous is not None and previous != overlay:
            self._entries.clear()
        self._revocations[source] = overlay
        return overlay


async def _units(conn: AsyncConnection) -> tuple[str, ...]:
    return tuple(str(unit) for unit in await conn.scalars(
        sa.select(REGISTRY.c.unit).distinct().order_by(REGISTRY.c.unit)
    ))


async def _expected_rows(conn: AsyncConnection) -> tuple[tuple[object, ...], ...]:
    rows: list[tuple[object, ...]] = []
    for unit in await _units(conn):
        rows.extend(await memory_area.wire.projected_graph_search_rows(conn, unit))
    return tuple(sorted(rows, key=lambda row: (str(row[1]), str(row[0]))))


def _keys_digest(rows: Iterable[tuple[object, ...]]) -> str:
    blob = json.dumps(list(rows), sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def image_digest(image: IndexImage) -> str:
    """A sha256 over the whole `graph_search` image."""
    blob = json.dumps(list(image.rows), sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


async def index_image(conn: AsyncConnection) -> IndexImage:
    """`conn`'s derived graph index as an `IndexImage`."""
    row = GRAPH_SEARCH.c
    result = await conn.execute(sa.select(
        row.graph_id, row.unit, row.text, sa.cast(row.embedding, sa.Text).label("vector"),
        row.embedding_model, row.embedded_at, row.embed_attempts, row.embed_error,
        row.embed_input, *(row[k] for k in GRAPH_SEARCH_PLANES),
    ).where(not_revoked()).order_by(row.unit, row.graph_id))
    return IndexImage(tuple(tuple(r) for r in result))


async def _apply_index_image(target: AsyncConnection, image: IndexImage) -> None:
    """Replace the derived index with `image` inside the caller's transaction."""
    await target.execute(sa.delete(GRAPH_SEARCH))
    stmt = sa.insert(GRAPH_SEARCH).values(
        graph_id=sa.bindparam("b_graph_id"), unit=sa.bindparam("b_unit"),
        text=sa.bindparam("b_text"),
        embedding=sa.cast(sa.bindparam("b_vector", type_=sa.Text), HALFVEC(EMBEDDING_DIMENSIONS)),
        embedding_model=sa.bindparam("b_embedding_model"),
        embedded_at=sa.bindparam("b_embedded_at"),
        embed_attempts=sa.bindparam("b_embed_attempts"),
        embed_error=sa.bindparam("b_embed_error"), embed_input=sa.bindparam("b_embed_input"),
        **{k: sa.bindparam(f"b_{k}", type_=GRAPH_SEARCH.c[k].type) for k in GRAPH_SEARCH_PLANES},
    )
    params = [
        {
            "b_graph_id": r[0], "b_unit": r[1], "b_text": r[2], "b_vector": r[3],
            "b_embedding_model": r[4], "b_embedded_at": r[5], "b_embed_attempts": r[6],
            "b_embed_error": r[7], "b_embed_input": r[8],
            **{f"b_{k}": value for k, value in zip(GRAPH_SEARCH_PLANES, r[9:], strict=True)},
        }
        for r in image.rows
    ]
    for start in range(0, len(params), 500):
        await target.execute(stmt, params[start:start + 500])


async def _coverage(conn: AsyncConnection, model: str) -> Coverage:
    row = GRAPH_SEARCH.c
    current = sa.and_(row.embedding.isnot(None), row.embedding_model == model)
    given_up = sa.and_(~current, row.embed_attempts >= EMBED_MAX_ATTEMPTS)
    result = (await conn.execute(sa.select(
        sa.func.count().filter(current),
        sa.func.count().filter(sa.and_(~current, row.embed_attempts < EMBED_MAX_ATTEMPTS)),
        sa.func.count().filter(given_up),
    ).where(await _source_visibility(conn)))).one()
    return Coverage(*(int(v) for v in result))


async def _has_vectors(conn: AsyncConnection) -> bool:
    return bool((await conn.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'graph_search' "
        "AND column_name = 'embedding')"
    ))).scalar_one())


async def source_coverage(
    source_url: str, model_id: str, *, require_vectors: bool = True,
) -> Coverage:
    """The source's `graph_search` coverage for `model_id`, or refused."""
    model = fingerprint(model_id)
    engine = create_readonly_sql_engine(source_url)
    try:
        async with engine.connect() as conn:
            if not await _has_vectors(conn):
                raise GraphIndexRefusedError(
                    "the eval source holds no Cognitive Graph search index with vectors "
                    "(it predates migration 0175_graph_search); refresh it with "
                    "`make eval-source`"
                )
            coverage = await _coverage(conn, model)
    finally:
        await engine.dispose()
    if require_vectors and coverage.embedded == 0:
        raise GraphIndexRefusedError(
            f"the eval source holds no graph-search vector of {model!r}; refresh it with "
            "`make eval-source` once production's backfill has run"
        )
    if require_vectors and coverage.ratio < COVERAGE_FLOOR:
        raise GraphIndexRefusedError(
            f"the eval source's graph-search backfill is incomplete ({coverage.line()}, under "
            f"{COVERAGE_FLOOR}); every search would answer partial. Refresh it with "
            "`make eval-source` once production's backfill has finished"
        )
    return coverage


def refuse_low_coverage(sandbox: Coverage, source: Coverage) -> None:
    """Raise unless `sandbox` holds at least `COVERAGE_FLOOR` of `source`."""
    floor = COVERAGE_FLOOR * source.ratio
    if sandbox.ratio < floor:
        raise GraphIndexRefusedError(
            f"the sandbox's graph search index is under its floor ({sandbox.line()}; "
            f"floor {floor:.3f}, {COVERAGE_FLOOR} of the source's {source.ratio:.3f}); "
            "a draw on it would answer partial where production answers ok"
        )


async def _source_visibility(conn: AsyncConnection) -> sa.ColumnElement[bool] | sa.TextClause:
    if await conn.scalar(sa.text(
        "SELECT to_regprocedure('nora_graph_revoked(text,text,text,text)') IS NOT NULL"
    )):
        has_exchanges = await conn.scalar(
            sa.text("SELECT to_regclass('graph_exchange') IS NOT NULL")
        )
        return not_revoked() & GRAPH_SEARCH.c.table_name.is_distinct_from("graph_exchange") if (
            has_exchanges
        ) else not_revoked()
    return sa.text(
        "NOT EXISTS (SELECT FROM forget_request f WHERE f.unit = graph_search.unit "
        "AND f.state = 'live' AND f.targets @> ARRAY[graph_search.graph_id]) "
        "AND NOT EXISTS (SELECT FROM claim c WHERE c.unit = graph_search.unit "
        "AND c.id = graph_search.graph_id AND c.state IN ('hidden', 'tombstoned')) "
        "AND NOT EXISTS (SELECT FROM messages m WHERE m.unit = graph_search.unit "
        "AND m.graph_id = graph_search.graph_id AND m.hidden_at IS NOT NULL)"
    )


async def _adoptable_state(
    conn: AsyncConnection, model: str, *, unit: str, eligible_text: set[str],
    batch: int = _ADOPTION_BATCH,
) -> dict[str, tuple[Any, ...]]:
    """Read worker state per exact text, holding at most one batch of source locks."""
    row = GRAPH_SEARCH.c
    current = sa.and_(row.embedding.isnot(None), row.embedding_model == model)
    pending = sa.and_(row.embedding.is_(None), row.embed_input.isnot(None))
    text_matches = row.text == sa.any_(sa.bindparam("eligible_text", type_=sa.ARRAY(sa.Text)))
    async with conn.begin():
        if not await _has_vectors(conn):
            return {}
        visibility = await _source_visibility(conn)
        eligible = row.unit == unit, sa.or_(current, pending), visibility
        locks = await conn.scalar(sa.text(
            "SELECT to_regprocedure('nora_graph_visibility_lock(text,text)') IS NOT NULL"
        ))
        keys = (await conn.scalars(
            sa.select(row.graph_id).where(*eligible, text_matches).order_by(row.graph_id),
            {"eligible_text": sorted(eligible_text)},
        )).all()
    read = sa.select(
        row.text, sa.cast(row.embedding, sa.Text).label("vector"), row.embedding_model,
        row.embedded_at, row.embed_attempts, row.embed_error, row.embed_input,
    ).where(*eligible).order_by(row.graph_id)
    state: dict[str, tuple[Any, ...]] = {}
    for start in range(0, len(keys), batch):
        ids = keys[start:start + batch]
        async with conn.begin():
            if locks:
                await conn.execute(sa.text(
                    "SELECT nora_graph_visibility_lock(:unit, graph_id) "
                    "FROM unnest(CAST(:ids AS text[])) AS batch(graph_id) ORDER BY graph_id"
                ), {"unit": unit, "ids": ids})
            # Recheck visibility after a concurrent forget could have won the lock.
            for r in await conn.execute(read.where(row.graph_id.in_(ids))):
                if r.text not in eligible_text:
                    continue
                prior = state.get(r.text)
                if prior is None or (prior[0] is None and r.vector is not None):
                    state[r.text] = tuple(r)[1:]
    return state


def _state_digest(state: dict[tuple[str, str], tuple[Any, ...]]) -> str:
    blob = json.dumps(sorted(state.items()), default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


async def _source_adoption(
    source: AsyncConnection, rows: Iterable[tuple[object, ...]], model: str,
    *, batch: int = _ADOPTION_BATCH,
) -> dict[tuple[str, str], tuple[Any, ...]]:
    texts: dict[str, set[str]] = {}
    for row in rows:
        texts.setdefault(str(row[1]), set()).add(str(row[2]))
    state = {}
    for unit, eligible in texts.items():
        found = await _adoptable_state(source, model, unit=unit, eligible_text=eligible,
                                       batch=batch)
        state.update({(unit, text): worker for text, worker in found.items()})
    return state


async def _adopt_worker_state(
    source: AsyncConnection, target: AsyncConnection, *, model: str, batch: int = _ADOPTION_BATCH,
) -> None:
    """Copy worker state for exactly equal indexed text."""
    row = GRAPH_SEARCH.c
    updates = []
    target_rows = (await target.execute(sa.select(
        row.graph_id, row.unit, row.text,
    ).where(row.embedding.is_(None), row.embed_attempts == 0, row.embed_input.is_(None),
            not_revoked()))).all()
    source_rows = await _source_adoption(source, (tuple(r) for r in target_rows), model,
                                         batch=batch)
    for t in target_rows:
        adopted = source_rows.get((str(t.unit), str(t.text)))
        if adopted is not None:
            updates.append({
                "b_graph_id": t.graph_id, "b_unit": t.unit, "b_vector": adopted[0],
                "b_embedding_model": adopted[1], "b_embedded_at": adopted[2],
                "b_embed_attempts": adopted[3], "b_embed_error": adopted[4],
                "b_embed_input": adopted[5],
            })
    stmt = sa.update(GRAPH_SEARCH).where(
        row.graph_id == sa.bindparam("b_graph_id"), row.unit == sa.bindparam("b_unit"),
        not_revoked(),
    ).values(
        embedding=sa.cast(sa.bindparam("b_vector", type_=sa.Text), HALFVEC(EMBEDDING_DIMENSIONS)),
        embedding_model=sa.bindparam("b_embedding_model"),
        embedded_at=sa.bindparam("b_embedded_at"),
        embed_attempts=sa.bindparam("b_embed_attempts"),
        embed_error=sa.bindparam("b_embed_error"), embed_input=sa.bindparam("b_embed_input"),
    )
    for start in range(0, len(updates), batch):
        await target.execute(stmt, updates[start:start + batch])


async def _rebuild(conn: AsyncConnection) -> None:
    for unit in await _units(conn):
        await memory_area.wire.rebuild_graph_search(conn, unit)


async def index_sandbox(
    database_url: str, *, source_url: str, model_id: str,
    revocation_authority_url: str | None = None,
    cache: IndexCache | None = None, key: Hashable = (), require_vectors: bool = True,
    projection: Literal["rebuild", "initialize", "inherit"] = "rebuild",
) -> SandboxIndex:
    """Build or reuse the sandbox's Cognitive Graph search index."""
    started = time.monotonic()
    authority = require_revocation_authority(revocation_authority_url)
    model = fingerprint(model_id)
    try:
        overlay = (await cache.acquire_revocations(authority) if cache is not None
                   else await capture_restore_revocations(authority))
    except RevocationsUnavailableError as exc:
        raise GraphIndexRefusedError(str(exc)) from None
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition="graph_search_index",
                        **overlay.mark.as_revocation_receipt())
    source_cov = await source_coverage(source_url, model_id, require_vectors=require_vectors)
    target = create_sql_engine(database_url)
    source = create_readonly_sql_engine(source_url)
    reused = False
    image: IndexImage | None = None
    coverage: Coverage | None = None
    try:
        async with target.begin() as dst:
            installed = await restore_mark_in(dst)
            if installed is None:
                await install_revocations_in(dst, overlay)
            elif installed != overlay.digest:
                raise GraphIndexRefusedError("source revocations changed before indexing")
        cache_key: Hashable = None
        built = None
        seeded_expected: tuple[tuple[object, ...], ...] = ()
        if cache is not None:
            async with source.connect() as src, target.connect() as conn:
                seeded_expected = await _expected_rows(conn)
                state_digest = _state_digest(await _source_adoption(src, seeded_expected, model))
            cache_key = (
                source_url, model, key, overlay.digest, _keys_digest(seeded_expected), state_digest,
            )
            built = cache.get(cache_key)
        if built is not None:
            async with target.begin() as dst:
                await _apply_index_image(dst, built.image)
                persisted = await index_image(dst)
                expected = await _expected_rows(dst)
                applied = tuple((*r[:3], *r[9:]) for r in persisted.rows)
                if persisted != built.image or applied != expected or expected != built.expected:
                    raise GraphIndexRefusedError(
                        "the graph index applied from an earlier build does not fit this "
                        "sandbox: the rows actually written differ from the build's, or "
                        "its searchable source rows differ from the build's; a reuse "
                        "must equal a build"
                    )
            reused = True
        else:
            async with source.connect() as src, target.begin() as dst:
                if projection == "initialize":
                    # A private template has no writers and restored rows skipped the triggers.
                    expected = await _expected_rows(dst)
                    await _apply_index_image(dst, IndexImage(tuple(
                        (*row[:3], None, None, None, 0, None, None, *row[3:])
                        for row in expected
                    )))
                elif projection == "rebuild":
                    await _rebuild(dst)
                await _adopt_worker_state(src, dst, model=model)
        async with target.connect() as conn:
            coverage = await _coverage(conn, model)
            if cache is not None and not reused:
                image = await index_image(conn)
    finally:
        await source.dispose()
        await target.dispose()
    if coverage is None:
        raise RuntimeError("index_sandbox finished without reading coverage")
    if require_vectors:
        refuse_low_coverage(coverage, source_cov)
    if cache is not None and image is not None:
        # The exact expected rows were the cache key's measured input; record
        # them so reuse proves the applied image against this sandbox too.
        cache.put(cache_key, _Built(image, seeded_expected))
    return SandboxIndex(coverage, source_cov, time.monotonic() - started, reused=reused)


async def check_served_model(url: str, model_id: str) -> str:
    """The GGUF file the embedder at `url` serves (/props), or refused."""
    want = model_file(model_id)
    try:
        served = await LlamaEmbedder(url, timeout_seconds=10.0).served_model()
    except EmbedderUnavailableError as exc:
        raise GraphIndexRefusedError(
            f"the embedder at {url} did not answer /props ({exc}); bring it up with "
            "`docker compose --profile embedder up -d embedder`"
        ) from exc
    if served != want:
        raise GraphIndexRefusedError(
            f"the embedder at {url} serves {served!r}, not {want!r}"
        )
    return served
