"""The Cognitive Graph search embedding worker: text as a document, media by their bytes.

A vector is stored with the served model's fingerprint only while its input is unchanged.
A failed row backs off; an unavailable embedder or custody never gives it up.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.memory_index import EmbedOutcome, nothing_to_embed
from nora.infra.blobs.cipher import InvalidTag
from nora.infra.embedder import (
    EmbedderRejectedError,
    EmbedderUnavailableError,
    EmbedInputRejectedError,
    LlamaEmbedder,
    TextVector,
)
from nora.infra.media_embedding import embed_media_bytes
from nora.infra.sql import graph_search_embed
from nora.infra.sql.embed_schedule import EMBED_MAX_ATTEMPTS
from nora.infra.sql.graph_search_embed import GraphEmbeddable

__all__ = ["INPUT_UNUSABLE", "MemoryEmbedWorker"]

#: The recorded error prefix of a row whose own bytes cannot be decoded for embedding.
INPUT_UNUSABLE = "unusable"

log = logging.getLogger("nora.infra.sql.memory_embed")


class _StoreAwayError(Exception):
    """The store of the pictures did not answer; the message is the error's class."""


class MemoryEmbedWorker:
    """Embed Cognitive Graph search text with the configured model fingerprint."""

    def __init__(
        self, engine: AsyncEngine, embedder: LlamaEmbedder, *,
        model: str, model_file: str, batch: int,
        metrics: Any = None, clock: Callable[[], float] = time.time,
        units: Callable[[], Iterable[str]] | None = None,
        blobs: Any = None, media_inputs: Any = None,
    ) -> None:
        self._engine = engine
        self._embedder = embedder
        self._model = model
        self._model_file = model_file
        self._batch = batch
        self._metrics = metrics
        self._clock = clock
        self._units = units
        self._ready = False
        self._store_away = False
        self._blobs = blobs
        # The query engine's read of a live, visible media item's bytes key and type.
        self._media_inputs = media_inputs

    async def _prepare(self) -> bool:
        """Confirm the served model once, then clear vectors of every other one."""
        try:
            served = await self._embedder.served_model()
        except (EmbedderUnavailableError, EmbedderRejectedError) as exc:
            log.warning("memory embed: cannot read the served model (%s)", exc)
            return False
        if served != self._model_file:
            log.error(
                "memory embed: the embedder serves %s, not the configured %s; "
                "embedding nothing", served, self._model_file,
            )
            return False
        async with self._engine.begin() as conn:
            cleared = await graph_search_embed.clear_other_models(conn, keep_model=self._model)
        if cleared:
            log.info("memory embed: cleared %d vectors of other models", cleared)
        self._ready = True
        return True

    async def run_once(self) -> int:
        """One batch. Returns the rows tried."""
        if not self._ready and not await self._prepare():
            return 0
        now = self._clock()
        async with self._engine.connect() as conn:
            units = tuple(self._units()) if self._units is not None else None
            picked = await graph_search_embed.pick(
                conn, limit=self._batch, now_ms=int(now * 1000), units=units,
            )
        tried = 0
        self._store_away = False
        for item in picked:
            outcome = await self._one(item)
            if outcome is None:
                continue
            tried += 1
            self._count(outcome)
            if outcome == "unavailable":
                break
        return tried

    def _count(self, outcome: EmbedOutcome) -> None:
        if self._metrics is not None:
            self._metrics.inc("nora_memory_embed_total", outcome=outcome)

    async def _one(self, item: GraphEmbeddable) -> EmbedOutcome | None:
        """Embed one row's text and store or record the result."""
        try:
            async with self._engine.begin() as conn:
                if not await graph_search_embed.lock_current(conn, item):
                    return None
                if item.embed_input == "text" and nothing_to_embed(item.kind, item.text):
                    await graph_search_embed.failed(
                        conn, item, error="empty", now_ms=int(self._clock() * 1000), counts=True,
                    )
                    return "empty"
            if item.embed_input == "bytes":
                data, media_type = await self._media_bytes(item)
                embedded = TextVector(
                    await embed_media_bytes(self._embedder, data, media_type), False,
                )
            else:
                embedded = await self._embedder.embed_document(item.text)
            async with self._engine.begin() as conn:
                current = await graph_search_embed.lock_current(conn, item)
                stored = current and await graph_search_embed.store(
                    conn, item, vector=embedded.vector, model=self._model,
                    now_ms=int(self._clock() * 1000),
                )
            if embedded.truncated and stored and self._metrics is not None:
                self._metrics.inc("nora_memory_embed_truncated_total", kind=item.kind)
            return "ok"
        except EmbedderUnavailableError as exc:
            log.warning("memory embed: unavailable (%s)", exc)
            await self._failed(item, f"unavailable:{exc}", counts=False)
            return "unavailable"
        except EmbedderRejectedError as exc:
            log.warning("memory embed: rejected (%s)", exc)
            # INPUT_UNUSABLE marks the input's own undecodable bytes apart from a refusal.
            kind = INPUT_UNUSABLE if isinstance(exc, EmbedInputRejectedError) else "rejected"
            await self._failed(item, f"{kind}:{exc}")
            return "rejected"
        except _StoreAwayError as exc:
            # It says nothing of this picture, so it never counts.
            if not self._store_away:
                log.warning("memory embed: the media store is away (%s)", exc)
            self._store_away = True
            await self._failed(item, f"unavailable:media store ({exc})", counts=False)
            return "error"
        except Exception as exc:  # noqa: BLE001 — recorded on that row, never re-raised
            log.warning("memory embed: error (%s)", type(exc).__name__)
            await self._failed(item, f"error:{type(exc).__name__}")
            return "error"

    async def _media_bytes(self, item: GraphEmbeddable) -> tuple[bytes, str]:
        """A missing reader, item or blob is unavailable: retried, never an empty vector."""
        if self._blobs is None or self._media_inputs is None:
            raise EmbedderUnavailableError("media custody unavailable")
        async with self._engine.connect() as conn:
            found = (await self._media_inputs(conn, item.unit, (item.id,))).get(item.id)
        if found is None:
            raise EmbedderUnavailableError("media item unavailable")
        sha256, media_type = found
        if self._store_away:  # Each would wait for it in turn, and the text behind them all.
            raise _StoreAwayError("not asked again")
        try:
            data = await self._blobs.get(key=sha256)
        except (InvalidTag, ValueError, EmbedderUnavailableError):
            raise  # Damaged bytes, which no later try changes, or a store that names its outage.
        except Exception as exc:
            raise _StoreAwayError(type(exc).__name__) from exc
        if data is None:
            raise EmbedderUnavailableError("media bytes unavailable")
        return data, media_type

    async def _failed(
        self, item: GraphEmbeddable, error: str, *, counts: bool = True,
    ) -> None:
        """Record the failure on the row; outages back off without giving it up."""
        async with self._engine.begin() as conn:
            attempts = await graph_search_embed.failed(
                conn, item, error=error, now_ms=int(self._clock() * 1000), counts=counts,
            )
        if counts and attempts >= EMBED_MAX_ATTEMPTS:
            log.warning(
                "memory embed: row %s given up after %d attempts (%s)",
                item.id, attempts, error,
            )
            self._count("given_up")
