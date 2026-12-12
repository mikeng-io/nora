"""Build, adopt, embed and reuse an eval sandbox's scoped graph-search index.

Rebuilt with production's projection; worker state is copied only for an identical input;
the rest is embedded by the production worker. Each kind under the floor of its own rows
refuses the draw. A cached reuse must read back exactly the build's image and source keys.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Hashable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Literal

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora import memory as memory_area
from nora.infra.embedder import (
    EmbedderRejectedError,
    EmbedderUnavailableError,
    LlamaEmbedder,
    TextVector,
    fingerprint,
    model_file,
)
from nora.infra.sql import create_readonly_sql_engine, create_sql_engine, graph_search_embed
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
from nora.infra.sql.memory_embed import INPUT_UNUSABLE, MemoryEmbedWorker
from nora.infra.sql.schema import EMBEDDING_DIMENSIONS
from nora.subject.decoder_admission import PinnedDecoders, decoders_admitted
from nora.subject.eval_evidence import current
from nora.subject.media_custody import SandboxMediaCustody
from nora.subject.sandbox_apply_time import record_apply_times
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
_EMBED_BATCH = 64
#: The worker's errors when no custody is wired or custody holds no such object
#: (`MemoryEmbedWorker._media_bytes`): the sandbox cannot supply the input, so not owed.
_INPUT_UNREACHABLE = (
    "unavailable:media custody unavailable", "unavailable:media bytes unavailable",
)


class GraphIndexRefusedError(RuntimeError):
    """The graph surface cannot be measured on this source or sandbox."""


@dataclass(frozen=True, slots=True)
class Coverage:
    """`graph_search` rows owing or holding a vector of one model."""

    embedded: int
    owed: int
    given_up: int
    #: Rows whose input custody could not supply; never owed, never covered.
    unreachable: int = 0
    #: Rows whose supplied bytes cannot be decoded for embedding; never owed, never covered.
    unusable: int = 0

    @property
    def ratio(self) -> float:
        """Of the rows the sandbox can supply an input for, the share holding a vector."""
        total = self.embedded + self.owed + self.given_up
        return 1.0 if total == 0 else self.embedded / total

    def counts(self) -> dict[str, int]:
        return {"embedded": self.embedded, "owed": self.owed, "given_up": self.given_up,
                "input_unreachable": self.unreachable, "input_unusable": self.unusable}

    def line(self) -> str:
        unreachable = f", {self.unreachable} input unreachable" if self.unreachable else ""
        unusable = f", {self.unusable} input unusable" if self.unusable else ""
        return (
            f"{self.embedded} with a vector, {self.owed} owed "
            f"({self.given_up} given up{unreachable}{unusable}): coverage {self.ratio:.3f}"
        )


@dataclass(frozen=True, slots=True)
class SandboxIndex:
    """What `index_sandbox` built, for the per-sandbox read-back line."""

    coverage: Coverage
    source: Coverage
    seconds: float
    reused: bool = False
    #: Coverage per `graph_search.table_name`, the gate's unit.
    kinds: tuple[tuple[str, Coverage], ...] = ()
    #: Rows this build embedded with the declared embedder (adoption excluded).
    embedded_here: int = 0

    def line(self) -> str:
        how = "reused" if self.reused else "built"
        kinds = "; ".join(f"{name or 'untyped'} {c.line()}" for name, c in self.kinds)
        short = [name or "untyped" for name, c in self.kinds if c.unreachable]
        return (
            f"graph search index: {self.coverage.line()} "
            f"(source {self.source.ratio:.3f}), {how} in {self.seconds:.1f}s, "
            f"{self.embedded_here} embedded here"
            + (f"; by kind: {kinds}" if kinds else "")
            + (f"; short of input: {', '.join(short)}" if short else "")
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


def _counts(model: str) -> tuple[sa.ColumnElement[Any], ...]:
    row = GRAPH_SEARCH.c
    current = sa.and_(row.embedding.isnot(None), row.embedding_model == model)
    retrying = sa.and_(~current, row.embed_attempts < EMBED_MAX_ATTEMPTS)
    error = sa.func.coalesce(row.embed_error, "")
    unreachable = error.in_(_INPUT_UNREACHABLE)
    unusable = sa.and_(~current, error.startswith(f"{INPUT_UNUSABLE}:"))
    return (
        sa.func.count().filter(current),
        sa.func.count().filter(sa.and_(retrying, ~unreachable, ~unusable)),
        sa.func.count().filter(sa.and_(
            ~current, row.embed_attempts >= EMBED_MAX_ATTEMPTS, ~unusable)),
        sa.func.count().filter(sa.and_(retrying, unreachable)),
        sa.func.count().filter(unusable),
    )


async def _coverage(conn: AsyncConnection, model: str) -> tuple[tuple[str, Coverage], ...]:
    """Coverage per `table_name`, ordered by name, over the visible rows."""
    kind = sa.func.coalesce(GRAPH_SEARCH.c.table_name, "")
    result = await conn.execute(
        sa.select(kind, *_counts(model)).where(await _source_visibility(conn))
        .group_by(kind).order_by(kind),
    )
    return tuple((str(name), Coverage(*(int(v) for v in counts))) for name, *counts in result)


def _total(kinds: Iterable[tuple[str, Coverage]]) -> Coverage:
    counts = [c for _, c in kinds]
    return Coverage(*(sum(getattr(c, f) for c in counts)
                      for f in ("embedded", "owed", "given_up", "unreachable", "unusable")))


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
            coverage = _total(await _coverage(conn, model))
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


def refuse_low_coverage(kinds: Mapping[str, Coverage]) -> None:
    """Raise unless each kind holds a vector for `COVERAGE_FLOOR` of the rows it owes."""
    short = [f"{name or 'untyped'}: {c.line()}" for name, c in sorted(kinds.items())
             if c.ratio < COVERAGE_FLOOR]
    if short:
        raise GraphIndexRefusedError(
            f"the sandbox's graph search index is under its floor of {COVERAGE_FLOOR} "
            f"of its own rows ({'; '.join(short)}); a draw on it would answer partial "
            "where production answers ok"
        )


async def _source_visibility(conn: AsyncConnection) -> sa.ColumnElement[bool] | sa.TextClause:
    if await conn.scalar(sa.text(
        "SELECT to_regprocedure('nora_graph_revoked(text,text,text,text)') IS NOT NULL"
    )):
        return not_revoked()
    return sa.text(
        "NOT EXISTS (SELECT FROM forget_request f WHERE f.unit = graph_search.unit "
        "AND f.state = 'live' AND f.targets @> ARRAY[graph_search.graph_id]) "
        "AND NOT EXISTS (SELECT FROM claim c WHERE c.unit = graph_search.unit "
        "AND c.id = graph_search.graph_id AND c.state IN ('hidden', 'tombstoned')) "
        "AND NOT EXISTS (SELECT FROM messages m WHERE m.unit = graph_search.unit "
        "AND m.graph_id = graph_search.graph_id AND m.hidden_at IS NOT NULL)"
    )


def _input_key(text: object, sha256: str | None) -> str:
    return f"text:{text}" if sha256 is None else f"bytes:{sha256}"


async def _media_keys(conn: AsyncConnection, unit: str, ids: Iterable[str]) -> dict[str, str]:
    """Each visible media item's bytes key, read through the query engine."""
    found = await memory_area.wire.read_media_inputs(conn, unit, ids)
    return {graph_id: sha256 for graph_id, (sha256, _) in found.items()}


async def _adoption_inputs(
    conn: AsyncConnection, rows: Iterable[tuple[object, ...]],
) -> tuple[tuple[object, ...], ...]:
    """Projected rows with the input their vector embeds: a media item's bytes or the text."""
    rows = tuple(rows)
    media: dict[tuple[str, str], str] = {}
    for unit in {str(row[1]) for row in rows}:
        ids = [str(row[0]) for row in rows if str(row[1]) == unit]
        media.update({(unit, k): v for k, v in (await _media_keys(conn, unit, ids)).items()})
    return tuple(
        (row[0], row[1], row[2], _input_key(row[2], media.get((str(row[1]), str(row[0])))))
        for row in rows
    )


async def _adoptable_state(
    conn: AsyncConnection, model: str, *, unit: str, eligible_inputs: set[str],
    batch: int = _ADOPTION_BATCH,
) -> dict[str, tuple[Any, ...]]:
    """Read worker state per exact embedded input, holding at most one batch of source locks."""
    row = GRAPH_SEARCH.c
    current = sa.and_(row.embedding.isnot(None), row.embedding_model == model)
    pending = sa.and_(row.embedding.is_(None), row.embed_input.isnot(None))
    media = sa.func.coalesce(row.table_name == "media_item", sa.false())
    eligible_text = sorted(key[5:] for key in eligible_inputs if key.startswith("text:"))
    text_matches = sa.and_(~media, row.text == sa.any_(
        sa.bindparam("eligible_text", type_=sa.ARRAY(sa.Text)),
    ))
    async with conn.begin():
        if not await _has_vectors(conn):
            return {}
        visibility = await _source_visibility(conn)
        eligible = row.unit == unit, sa.or_(current, pending), visibility
        locks = await conn.scalar(sa.text(
            "SELECT to_regprocedure('nora_graph_visibility_lock(text,text)') IS NOT NULL"
        ))
        keys = (await conn.scalars(
            sa.select(row.graph_id).where(*eligible, sa.or_(text_matches, media))
            .order_by(row.graph_id),
            {"eligible_text": eligible_text},
        )).all()
    read = sa.select(
        row.text, sa.cast(row.embedding, sa.Text).label("vector"), row.embedding_model,
        row.embedded_at, row.embed_attempts, row.embed_error, row.embed_input,
        row.graph_id, media.label("media"),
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
            found = (await conn.execute(read.where(row.graph_id.in_(ids)))).all()
            bytes_of = await _media_keys(conn, unit, (r.graph_id for r in found if r.media))
            for r in found:
                if r.media and r.graph_id not in bytes_of:
                    continue
                key = _input_key(r.text, bytes_of.get(r.graph_id) if r.media else None)
                if key not in eligible_inputs:
                    continue
                prior = state.get(key)
                if prior is None or (prior[0] is None and r.vector is not None):
                    state[key] = tuple(r)[1:7]
    return state


def _state_digest(state: dict[tuple[str, str], tuple[Any, ...]]) -> str:
    blob = json.dumps(sorted(state.items()), default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


async def _source_adoption(
    source: AsyncConnection, rows: Iterable[tuple[object, ...]], model: str,
    *, batch: int = _ADOPTION_BATCH,
) -> dict[tuple[str, str], tuple[Any, ...]]:
    inputs: dict[str, set[str]] = {}
    for row in rows:
        inputs.setdefault(str(row[1]), set()).add(str(row[3]))
    state = {}
    for unit, eligible in inputs.items():
        found = await _adoptable_state(source, model, unit=unit, eligible_inputs=eligible,
                                       batch=batch)
        state.update({(unit, key): worker for key, worker in found.items()})
    return state


async def _adopt_worker_state(
    source: AsyncConnection, target: AsyncConnection, *, model: str, batch: int = _ADOPTION_BATCH,
    media_failures: bool = True,
) -> None:
    """Copy worker state for exactly equal embedded input: indexed text, or held bytes."""
    row = GRAPH_SEARCH.c
    updates = []
    pending = (await target.execute(sa.select(
        row.graph_id, row.unit, row.text, row.table_name == "media_item",
    ).where(row.embedding.is_(None), row.embed_attempts == 0, row.embed_input.is_(None),
            not_revoked()))).all()
    # A media row adopts only by its item's bytes; one not visible adopts nothing.
    media = {r[:2] for r in pending if r[3]}
    keyed = await _adoption_inputs(target, (r[:3] for r in pending))
    target_rows = [r for r in keyed if r[:2] not in media or str(r[3]).startswith("bytes:")]
    source_rows = await _source_adoption(source, target_rows, model, batch=batch)
    for t in target_rows:
        adopted = source_rows.get((str(t[1]), str(t[3])))
        # A source's media miss was its own custody's; a sandbox with custody reads again.
        if adopted is not None and (media_failures or adopted[0] is not None
                                    or t[:2] not in media):
            updates.append({
                "b_graph_id": t[0], "b_unit": t[1], "b_vector": adopted[0],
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
    # One visibility hold for the whole rebuild, not a lock per searchable row.
    await conn.execute(sa.text("SELECT nora_graph_visibility_hold()"))
    for unit in await _units(conn):
        await memory_area.wire.rebuild_graph_search(conn, unit)


async def _seeded_rows(
    conn: AsyncConnection, projection: str,
) -> tuple[tuple[object, ...], ...]:
    """The rows an index is built from: projected, or the inherited index's own keys."""
    if projection != "inherit":
        return await _expected_rows(conn)
    return tuple((*r[:3], *r[9:]) for r in (await index_image(conn)).rows)


class _WatchedEmbedder(LlamaEmbedder):
    """Counts this pass's outages: a custody miss never reaches the embedder."""

    outages = 0

    async def served_model(self) -> str:
        try:
            return await super().served_model()
        except (EmbedderUnavailableError, EmbedderRejectedError):
            # The worker reads either as "not ready" and embeds nothing.
            self.outages += 1
            raise

    async def embed_document(self, text: str) -> TextVector:
        try:
            return await super().embed_document(text)
        except EmbedderUnavailableError:
            self.outages += 1
            raise

    async def embed_image(self, data: bytes) -> list[float]:
        try:
            return await super().embed_image(data)
        except EmbedderUnavailableError:
            self.outages += 1
            raise


class _RowFailures:
    """The worker's metrics sink: counts the rows it recorded as rejected or errored."""

    failed = 0

    def inc(self, name: str, **labels: str) -> None:
        if name == "nora_memory_embed_total" and labels.get("outcome") in ("rejected", "error"):
            self.failed += 1


async def _embed_owed(
    engine: AsyncEngine, embedder_url: str, model_id: str,
    custody: SandboxMediaCustody | None = None, decoders: PinnedDecoders | None = None,
    *, now: float | None = None,
) -> int:
    """Embed each row the worker's queue holds, once; returns how many rows it failed."""
    now = time.time() if now is None else now
    async with engine.connect() as conn:
        if not await graph_search_embed.pick(conn, limit=1, now_ms=int(now * 1000)):
            return 0
    await check_served_model(embedder_url, model_id)
    embedder = _WatchedEmbedder(embedder_url)
    rows = _RowFailures()
    # A frozen clock backs off every failed row past this pass: each is tried once.
    worker = MemoryEmbedWorker(
        engine, embedder, model=fingerprint(model_id),
        model_file=model_file(model_id), batch=_EMBED_BATCH, clock=lambda: now, metrics=rows,
        blobs=custody, media_inputs=memory_area.wire.read_media_inputs if custody else None,
    )
    # The worker reads its outage before preparation as nothing tried: check after the loop.
    # A trial's guard admits the pinned media decoders for this pass alone.
    with decoders_admitted(decoders) if decoders is not None else nullcontext():
        while (await worker.run_once() and not embedder.outages
               and not (custody is not None and custody.outages)):
            pass
    if embedder.outages:
        raise GraphIndexRefusedError(
            f"the embedder at {embedder_url} went unavailable while indexing; "
            "nothing is graded on a partial index"
        )
    if custody is not None and custody.outages:
        raise GraphIndexRefusedError(
            f"the media custody at {custody.url} failed other than a missing object "
            "while indexing; nothing is graded on a partial index"
        )
    return rows.failed


async def _cache_key(
    source: AsyncEngine, target: AsyncEngine, *, source_url: str, model: str, key: Hashable,
    overlay: RestoreRevocations, projection: str, embeds: bool, custody: bool,
) -> tuple[Hashable, tuple[tuple[object, ...], ...]]:
    """The seeded rows, their embedded inputs, the adoptable state and whether it embeds."""
    async with source.connect() as src, target.connect() as conn:
        seeded = await _seeded_rows(conn, projection)
        inputs = await _adoption_inputs(conn, seeded)
        state_digest = _state_digest(await _source_adoption(src, inputs, model))
    return (
        source_url, model, key, overlay.digest, projection, embeds, custody,
        _keys_digest(seeded), _keys_digest(inputs), state_digest,
    ), seeded


async def _reuse(target: AsyncEngine, built: _Built, projection: str) -> None:
    async with target.begin() as dst:
        seeded = await _seeded_rows(dst, projection)
        await _apply_index_image(dst, built.image)
        persisted = await index_image(dst)
        applied = tuple((*r[:3], *r[9:]) for r in persisted.rows)
        if persisted != built.image or applied != seeded or seeded != built.expected:
            raise GraphIndexRefusedError(
                "the graph index applied from an earlier build does not fit this "
                "sandbox: the rows actually written differ from the build's, or "
                "its searchable source rows differ from the build's; a reuse "
                "must equal a build"
            )


async def _build(
    source: AsyncEngine, target: AsyncEngine, *, model: str, projection: str,
    custody: bool = False,
) -> None:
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
        await _adopt_worker_state(src, dst, model=model, media_failures=not custody)


async def index_sandbox(
    database_url: str, *, source_url: str, model_id: str,
    revocation_authority_url: str | None = None,
    cache: IndexCache | None = None, key: Hashable = (), require_vectors: bool = True,
    projection: Literal["rebuild", "initialize", "inherit"] = "rebuild",
    embedder_url: str | None = None, media_custody: SandboxMediaCustody | None = None,
    decoders: PinnedDecoders | None = None, draw: bool = True,
) -> SandboxIndex:
    """Build or reuse the sandbox's Cognitive Graph search index; a `draw` records its apply times.

    With `embedder_url`, a build embeds what adoption left owed, media by `media_custody`'s
    bytes; a reuse calls no embedder and reads no custody. The gate is the sandbox's rows.
    """
    started = time.monotonic()
    authority = require_revocation_authority(revocation_authority_url)
    model = fingerprint(model_id)
    custody = media_custody if embedder_url is not None else None
    try:
        overlay = (await cache.acquire_revocations(authority) if cache is not None
                   else await capture_restore_revocations(authority))
    except RevocationsUnavailableError as exc:
        raise GraphIndexRefusedError(str(exc)) from None
    if (evidence := current()) is not None:
        evidence.record("revocation.acquired", acquisition="graph_search_index",
                        **overlay.mark.as_revocation_receipt())
    # The source is measured for the read-back line; the gate is the sandbox's own rows.
    source_cov = await source_coverage(source_url, model_id, require_vectors=False)
    target = create_sql_engine(database_url)
    source = create_readonly_sql_engine(source_url)
    built: _Built | None = None
    image: IndexImage | None = None
    embedded_here = adopted = 0
    try:
        async with target.begin() as dst:
            installed = await restore_mark_in(dst)
            if installed is None:
                await install_revocations_in(dst, overlay)
            elif installed != overlay.digest:
                raise GraphIndexRefusedError("source revocations changed before indexing")
        cache_key: Hashable = None
        seeded: tuple[tuple[object, ...], ...] = ()
        if cache is not None:
            cache_key, seeded = await _cache_key(
                source, target, source_url=source_url, model=model, key=key, overlay=overlay,
                projection=projection, embeds=embedder_url is not None,
                custody=custody is not None,
            )
            built = cache.get(cache_key)
        if built is not None:
            await _reuse(target, built, projection)
        else:
            await _build(source, target, model=model, projection=projection,
                         custody=custody is not None)
            if embedder_url is not None:
                async with target.connect() as conn:
                    adopted = _total(await _coverage(conn, model)).embedded
                await _embed_owed(target, embedder_url, model_id, custody, decoders)
        async with target.connect() as conn:
            if draw:
                await record_apply_times(conn)
            kinds = await _coverage(conn, model)
            coverage = _total(kinds)
            if embedder_url is not None and built is None:
                embedded_here = coverage.embedded - adopted
            if cache is not None and built is None:
                image = await index_image(conn)
    finally:
        await source.dispose()
        await target.dispose()
    if require_vectors:
        refuse_low_coverage(dict(kinds))
    if cache is not None and image is not None:
        # The exact seeded rows were the cache key's measured input; record
        # them so reuse proves the applied image against this sandbox too.
        cache.put(cache_key, _Built(image, seeded))
    return SandboxIndex(coverage, source_cov, time.monotonic() - started,
                        reused=built is not None, kinds=kinds, embedded_here=embedded_here)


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
