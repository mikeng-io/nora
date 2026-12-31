"""Copy bytes before storing because a handle promises custody. Model comprehension can finish later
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
from nora.domain.owed_readings import OwedReadings, Turn
from nora.domain.ports import (
    BlobStore,
    MediaDescription,
    MediaInterpreter,
    MediaObjectStore,
)
from nora.domain.usage import usage_of_unit, usage_unit
from nora.obs.tracing import TRACE_KIND, annotate, failed, span

log = logging.getLogger("nora.ingest.comprehension")

# Only readable media types qualify for comprehension, excluding archives and unsupported stickers.
COMPREHENSIBLE_TOPS = ("image", "video", "audio")

# Limit concurrency to four because each job holds decrypted and base64 copies and video can require
# multiple calls. Bursts can wait off the listener path.
DEFAULT_MAX_CONCURRENT = 4

# A turn at an owed reading lasts 600 s and a read is cut off at 540 s, because a turn that ran out
# under a live reader would be read and paid for twice.
TURN_SECONDS = 600
READ_SECONDS = 540
#: The wait before each later look at an item that could not be read; after the last, no more.
AGAIN_AFTER_SECONDS = (60, 600, 3_600, 4 * 3_600, 12 * 3_600)
MOST_LOOKS = len(AGAIN_AFTER_SECONDS)
#: The longest time since it was last sent that an unread item may still be read.
TOO_OLD_SECONDS = 3 * 86_400
LOOK_SECONDS = 60.0
DUE_PER_LOOK = 20
#: Reasons that every later try would repeat under the same settings.
FINAL_REASONS = frozenset({
    "too_large", "unsupported_format", "unsupported_payload", "no_text_describer",
    "no_image_describer", "no_video_describer", "no_audio_describer", "too_old", "disabled",
    "never_finished", "refused",
})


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


def _readable(blob: MediaBlob) -> bool:
    return blob.media_type.partition("/")[0].lower() in COMPREHENSIBLE_TOPS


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
        owed: OwedReadings | None = None,
        clock: Callable[[], float] = time.time,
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
        self._owed = owed
        self._clock = clock

    async def schedule(
        self,
        *,
        subjects: tuple[Subject, ...],
        platform: str,
        conversation_id: str,
        person: PersonRef | None,
        timestamp: int,
    ) -> None:
        """Schedule reads after custody so every subject has retrievable bytes without blocking
        ingest. Each is marked as owed first, because the spawned read dies with the process."""
        for subject in subjects:
            if subject.label == "sticker" and not self._stickers_enabled:
                continue
            owed = await self._owe(subject, platform=platform, conversation_id=conversation_id)
            if subject.blob.sha256 in self._inflight:
                continue
            self._inflight.add(subject.blob.sha256)
            self._spawn(self._run(
                subject=subject, platform=platform,
                conversation_id=conversation_id, person=person, timestamp=timestamp, owed=owed,
            ))

    def is_reading(self, sha256: str) -> bool:
        return sha256 in self._inflight

    def keep_no_record(self) -> None:
        """Read what arrives and nothing later: no item is marked as owed or looked at again."""
        self._owed = None

    async def run(self) -> None:
        """Read what a stopped process or an outage left unread, at start and every minute."""
        while self._owed is not None:
            try:
                await self.read_due()
            except Exception:
                log.exception("looking for owed readings failed")
                self._metrics.inc("nora_errors_total", stage="owed_readings")
            await asyncio.sleep(LOOK_SECONDS)

    async def read_due(self) -> None:
        """Read the due items one after another, so arriving media keeps the other slots."""
        if self._owed is None:
            return
        for item in await self._owed.due_readings(now_ms=self._now_ms(), limit=DUE_PER_LOOK):
            if item.sha256 in self._inflight:
                continue
            self._inflight.add(item.sha256)
            with usage_of_unit(item.unit):
                await self._run(
                    subject=Subject(
                        blob=MediaBlob(item.sha256, item.media_type, item.size), label=item.label,
                        transcript=item.content if item.label in CONTENT_LABELS else "",
                    ),
                    platform=item.platform, conversation_id=item.conversation_id, person=None,
                    timestamp=0, owed=self._owed, look=True,
                )

    async def _owe(
        self, subject: Subject, *, platform: str, conversation_id: str,
    ) -> OwedReadings | None:
        """Mark a readable subject as owed and give where; None leaves it one unmarked read."""
        if self._owed is None or not _readable(subject.blob):
            return None
        try:
            await self._owed.owe(
                sha256=subject.blob.sha256, label=subject.label, platform=platform,
                conversation_id=conversation_id, now_ms=self._now_ms(), most_looks=MOST_LOOKS,
                unit=usage_unit(),
            )
        except Exception:
            log.exception("could not mark %s as owed a reading", subject.blob.handle)
            return None
        return self._owed

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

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
        person: PersonRef | None, timestamp: int, owed: OwedReadings | None = None,
        look: bool = False,
    ) -> None:
        """Contain background errors and release the slot on every exit."""
        try:
            # Hold the slot for the entire job because deduplication limits identical bytes but
            # cannot bound distinct attachments.
            async with self._slots:
                await self._read(
                    subject=subject, platform=platform,
                    conversation_id=conversation_id, person=person,
                    timestamp=timestamp, owed=owed, look=look,
                )
        except Exception:
            log.exception("media comprehension failed for %s", subject.blob.handle)
            self._count(platform, subject.label, "unavailable", "error")
        finally:
            self._inflight.discard(subject.blob.sha256)

    async def _read(
        self, *, subject: Subject, platform: str, conversation_id: str,
        person: PersonRef | None, timestamp: int, context: str = "",
        owed: OwedReadings | None = None, look: bool = False,
    ) -> Perceived:
        """Run one bounded read, in the trace of the message or the turn that wants it."""
        try:
            with span(
                "comprehend",
                **{
                    TRACE_KIND: "generation",
                    "nora.loop": "ingest",
                    "nora.pass_kind": "comprehend",
                    # Not the room: the span above says it, where it is nobody's number.
                    "nora.platform": platform,
                    "nora.media_label": subject.label,
                    "nora.media_handle": subject.blob.handle,
                },
            ):
                return await self._comprehend(
                    subject=subject, platform=platform,
                    conversation_id=conversation_id, person=person,
                    timestamp=timestamp, context=context, owed=owed, look=look,
                )
        except Exception:
            log.exception("media comprehension failed for %s", subject.blob.handle)
            return self._count(platform, subject.label, "unavailable", "error")

    async def _comprehend(
        self, *, subject: Subject, platform: str, conversation_id: str,
        person: PersonRef | None, timestamp: int, context: str = "",
        owed: OwedReadings | None = None, look: bool = False,
    ) -> Perceived:
        blob, label = subject.blob, subject.label
        if not _readable(blob):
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
        if look and existing is None:
            # Withdrawn or deleted since the look chose it; only a new arrival may read it.
            return self._count(platform, label, "unavailable", "withdrawn")
        if owed is None or (existing is None and blob.sha256 not in found.revoked):
            return await self._look(subject, existing, platform=platform, context=context)
        now_ms = self._now_ms()
        turn = await owed.take_turn(
            sha256=blob.sha256, now_ms=now_ms, until_ms=now_ms + TURN_SECONDS * 1000, look=look)
        if turn is None:
            return self._count(platform, label, "unavailable", "in_flight")
        if look and turn.looks > MOST_LOOKS + 1:
            # A look after the last one belongs to an item sent again whose own read was lost. Past
            # that, every reader died in its turn.
            seen = self._count(platform, label, "unavailable", "never_finished")
        else:
            seen = await self._look_in_turn(subject, existing, turn, platform=platform)
        if seen.status != "ok":
            await self._put_back(owed, subject, turn, seen.reason)
        return seen

    async def _look_in_turn(
        self, subject: Subject, existing: MediaObject | None, turn: Turn, *, platform: str,
    ) -> Perceived:
        """One try at an owed reading; every way it can fail comes back as a reason."""
        label = subject.label
        if self._now_ms() - turn.since_ms > TOO_OLD_SECONDS * 1000:
            return self._count(platform, label, "unavailable", "too_old")
        if label == "sticker" and not self._stickers_enabled:
            return self._count(platform, label, "unavailable", "disabled")
        try:
            async with asyncio.timeout(READ_SECONDS):
                return await self._look(subject, existing, platform=platform)
        except TimeoutError:
            return self._count(platform, label, "unavailable", "timeout")
        except Exception:
            log.exception("media comprehension failed for %s", subject.blob.handle)
            return self._count(platform, label, "unavailable", "error")

    async def _put_back(
        self, owed: OwedReadings, subject: Subject, turn: Turn, reason: str,
    ) -> None:
        """Set the next try, or give up when no later one could end differently."""
        wordless = subject.label in CONTENT_LABELS and not subject.transcript
        final = reason in FINAL_REASONS or wordless or turn.looks >= MOST_LOOKS
        if final:
            log.warning("gave up reading %s after %d later looks: %s",
                        subject.blob.handle, turn.looks, reason)
        await owed.put_back(
            sha256=subject.blob.sha256, until_ms=turn.until_ms, reason=reason,
            due_ms=None if final
            else self._now_ms() + AGAIN_AFTER_SECONDS[turn.looks] * 1000,
        )

    async def _look(
        self, subject: Subject, existing: MediaObject | None, *, platform: str,
        context: str = "",
    ) -> Perceived:
        """Ask the model about one unread subject and store what it says."""
        blob, label = subject.blob, subject.label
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
        if status == "unavailable":
            failed(reason)
        return Perceived(status, reason)
