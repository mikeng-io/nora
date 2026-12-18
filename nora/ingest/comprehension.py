"""Copy bytes before audit because a handle promises custody. Model comprehension can finish later
because an unread row claims nothing about content. Transcribe voice inline because its words are
conversation content. Detach long reads so they do not hold the ingest trace open. A wiring gap or
failure is unavailable, never nothing_found, which would claim the media holds nothing."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from nora.domain.media import (
    CONTENT_LABELS,
    MediaBlob,
    MediaObject,
)
from nora.domain.models import PersonRef
from nora.domain.ports import (
    BlobStore,
    MediaDescription,
    MediaInterpreter,
    MediaObjectStore,
)
from nora.obs.tracing import TRACE_KIND, annotate, attached, span

log = logging.getLogger("nora.ingest.comprehension")

# Only readable media types qualify for comprehension, excluding archives and unsupported stickers.
COMPREHENSIBLE_TOPS = ("image", "video", "audio")

# Limit concurrency to four because each job holds decrypted and base64 copies and video can require
# multiple calls. Bursts can wait off the listener path.
DEFAULT_MAX_CONCURRENT = 4


@dataclass(frozen=True)
class Perceived:
    """Keep status and metric reason together. Success has an empty reason."""

    status: str
    reason: str


@dataclass(frozen=True)
class Subject:
    """Represent one held attachment with its closed media label."""

    blob: MediaBlob
    label: str
    transcript: str = ""


class MediaComprehension:
    """Build one instance per process so separate compositions never share in-flight jobs. Use the
    ingest scheduler for shared background error logging."""

    def __init__(
        self,
        *,
        blobs: BlobStore,
        store: MediaObjectStore,
        interpreter: MediaInterpreter,
        metrics: Any,
        spawn: Callable[[Coroutine[Any, Any, None]], None],
        stickers_enabled: bool = True,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
    ) -> None:
        self._blobs = blobs
        self._store = store
        self._interpreter = interpreter
        self._metrics = metrics
        self._spawn = spawn
        # `[media] sticker_descriptions`. Off excludes stickers from the read
        # and nothing else — the identity ladder in `StickerReader` is custody
        # and stays on, because it is what makes a repeat sighting free.
        self._stickers_enabled = stickers_enabled
        self._inflight: set[str] = set()
        # See `_run`: the bound is on the COUNT of in-flight reads, because
        # each one holds a decrypted blob and its base64 copy.
        self._slots = asyncio.Semaphore(max(1, max_concurrent))

    def schedule(
        self,
        *,
        subjects: tuple[Subject, ...],
        platform: str,
        conversation_id: str,
        person: PersonRef | None,
        timestamp: int,
    ) -> None:
        """Schedule reads after custody so every subject has retrievable bytes without blocking
        ingest."""
        for subject in subjects:
            if subject.label == "sticker" and not self._stickers_enabled:
                continue
            if subject.blob.sha256 in self._inflight:
                continue
            self._inflight.add(subject.blob.sha256)
            self._spawn(self._run(
                subject=subject, platform=platform,
                conversation_id=conversation_id, person=person, timestamp=timestamp,
            ))

    async def perceive(
        self, *, subject: Subject, platform: str, context: str = "",
    ) -> Perceived:
        """Return the reading status and reason for one subject in its supplied context. Never
        raises; bytes already in flight from a room answer unavailable."""
        if subject.blob.sha256 in self._inflight:
            return Perceived("unavailable", "in_flight")
        self._inflight.add(subject.blob.sha256)
        try:
            async with self._slots:
                return await self._read(
                    subject=subject, platform=platform, conversation_id="",
                    person=None, timestamp=0, context=context,
                )
        except Exception:
            log.exception("media comprehension failed for %s", subject.blob.handle)
            return self._count(platform, subject.label, "unavailable", "error")
        finally:
            self._inflight.discard(subject.blob.sha256)

    async def _run(
        self, *, subject: Subject, platform: str, conversation_id: str,
        person: PersonRef | None, timestamp: int,
    ) -> None:
        """Contain background errors and release the slot on every exit."""
        try:
            # Hold the slot for the entire job because deduplication limits identical bytes but
            # cannot bound distinct attachments.
            async with self._slots:
                await self._read(
                    subject=subject, platform=platform,
                    conversation_id=conversation_id, person=person,
                    timestamp=timestamp,
                )
        except Exception:
            log.exception("media comprehension failed for %s", subject.blob.handle)
            self._count(platform, subject.label, "unavailable", "error")
        finally:
            self._inflight.discard(subject.blob.sha256)

    async def _read(
        self, *, subject: Subject, platform: str, conversation_id: str,
        person: PersonRef | None, timestamp: int, context: str = "",
    ) -> Perceived:
        """Run one bounded read under its own trace root."""
        try:
            # Detach first because create_task copies the caller's trace context.
            with attached(None), span(
                "comprehend",
                **{
                    TRACE_KIND: "generation",
                    "nora.loop": "ingest",
                    "nora.pass_kind": "comprehend",
                    "nora.platform": platform,
                    "nora.conversation_id": conversation_id,
                    "nora.media_label": subject.label,
                    "nora.media_handle": subject.blob.handle,
                },
            ):
                return await self._comprehend(
                    subject=subject, platform=platform,
                    conversation_id=conversation_id, person=person,
                    timestamp=timestamp, context=context,
                )
        except Exception:
            log.exception("media comprehension failed for %s", subject.blob.handle)
            return self._count(platform, subject.label, "unavailable", "error")

    async def _comprehend(
        self, *, subject: Subject, platform: str, conversation_id: str,
        person: PersonRef | None, timestamp: int, context: str = "",
    ) -> Perceived:
        blob, label = subject.blob, subject.label
        top = blob.media_type.partition("/")[0].lower()
        if top not in COMPREHENSIBLE_TOPS:
            # A REAL answer about these bytes, not a failure: nothing here will
            # ever read a PDF, and saying so is what stops the job retrying it
            # on every future sighting.
            return self._count(platform, label, "nothing_found", "unreadable")

        # Use lookup because get cannot distinguish an index outage from unread media.
        found = await self._store.lookup(sha256s=(blob.sha256,))
        if not found.available:
            return self._count(platform, label, "unavailable", "store")
        existing = found.objects.get(blob.sha256)
        if existing is not None and self._already_read(existing, label):
            # Avoid counting duplicate sightings as successful reads when no comprehension ran.
            return self._count(platform, label, "nothing_found", "already_read")

        started = time.perf_counter()
        if label in CONTENT_LABELS:
            result = await self._read_transcript(subject)
            content = subject.transcript
        else:
            data = await self._bytes(blob)
            if data is None:
                # Custody said the bytes were held and the store cannot produce
                # them — a rotated key, a pruned volume. `unavailable`, never
                # `nothing_found`: this says nothing about what the image was.
                return self._count(platform, label, "unavailable", "blob")
            # The context rides only when there is one, so a describer that
            # takes none (a room's media never has one) is called as before.
            extra = {"context": context} if context else {}
            result = await self._interpreter.describe(
                data=data, media_type=blob.media_type, label=label, **extra,
            )
            content = result.content
        self._metrics.observe(
            "nora_media_comprehension_seconds", time.perf_counter() - started,
        )

        if not result.available:
            status = self._count(platform, label, "unavailable", result.reason or "vision")
            if label in CONTENT_LABELS and content:
                if existing is not None and existing.content == content:
                    # An empty text model disables summaries. Skip rewriting identical stored words
                    # on every sighting.
                    return status
                # Keep voice transcripts even when summarization fails because the words are the
                # conversation content.
                await self._store.comprehend(
                    sha256=blob.sha256, title="", description="",
                    content=content, model="",
                )
            return status

        # Use the result because media type cannot tell us which model wrote a voice note's text.
        model = result.model
        provenance = dict(result.provenance or {})
        # Trace the same model as the row. Omit private descriptions because the handle locates the
        # row.
        annotate(**{"nora.media_describe_model": model})
        stored = await self._store.comprehend(
            sha256=blob.sha256, title=result.title, description=result.text,
            content=content, model=model,
            # Return provenance per result because concurrent photo and video tasks share an
            # adapter.
            provenance=provenance,
        )
        if not stored:
            # A completed read without durable storage cannot count as successful comprehension.
            return self._count(platform, label, "unavailable", "store")
        return self._count(platform, label, "ok", "")

    async def _read_transcript(self, subject: Subject) -> MediaDescription:
        """Use inline speech recognition output for voice notes without invoking vision."""
        if not subject.transcript:
            # Silence or failed recognition leaves nothing to summarize.
            return MediaDescription(available=False, reason="empty")
        return await self._interpreter.summarize(text=subject.transcript)

    async def _bytes(self, blob: MediaBlob) -> bytes | None:
        """Reread custody to verify handles without retaining every payload across a burst."""
        try:
            return await self._blobs.get(key=blob.sha256) or None
        except Exception:
            log.exception("comprehension could not open blob %s", blob.handle)
            return None

    @staticmethod
    def _already_read(existing: MediaObject, label: str) -> bool:
        """Inline voice content alone cannot establish that the text summary pass ran."""
        if label in CONTENT_LABELS:
            return bool(existing.title or existing.description)
        return existing.comprehended

    def _count(self, platform: str, label: str, status: str, reason: str) -> Perceived:
        """Count one outcome, onto the metric and the span, and answer it."""
        self._metrics.inc(
            "nora_media_comprehension_total",
            platform=platform, label=label, status=status, reason=reason,
        )
        # Keep span and counter outcomes aligned for individual and aggregate reads.
        annotate(**{
            "nora.outcome": status,
            "nora.media_comprehension.reason": reason,
        })
        return Perceived(status, reason)
