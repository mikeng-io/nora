"""One model pass per medium, off the ingest path — the SPAWNED half of media custody."""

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

# What a comprehension job can be asked to read. Everything else — a PDF, an
# archive, a Discord lottie sticker declared `application/json` — is
# `nothing_found`: a final answer about those bytes rather than a failure, and
# never a model call that would produce prose about JSON.
COMPREHENSIBLE_TOPS = ("image", "video", "audio")

#: How many media reads may be in flight at once. Not a throughput knob — a memory and
#: quota one: each in-flight job holds a decrypted blob plus the base64 copy the request
#: carries, against ceilings of 8 MiB for a still and 100 MiB for a clip, and a video
#: job additionally runs up to `chunk_max` sequential model calls while it holds them.
DEFAULT_MAX_CONCURRENT = 4


@dataclass(frozen=True)
class Perceived:
    """One read's R-27 state and the reason beside it, the same pair
    `nora_media_comprehension_total` counts (`reason` is empty for `ok`)."""

    status: str
    reason: str


@dataclass(frozen=True)
class Subject:
    """One attachment to comprehend, as the custody stage saw it."""

    blob: MediaBlob
    label: str
    transcript: str = ""


class MediaComprehension:
    """The spawned comprehension job. One instance per process, built by the composition root
    — never a module-level singleton (CLAUDE.md's test-seam policy), which would make two
    tests share an in-flight map.
    """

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
        """Queue a read for every attachment worth reading. Returns at once."""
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
        """Read one subject now and answer its R-27 state (`ok`, `nothing_found`,
        `unavailable`) with its reason. `context` is what the describer is told it is
        reading, a sentence of system facts.
        """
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
        """Total: never raises, always releases the in-flight slot."""
        try:
            # THE CONCURRENCY SLOT, held around the WHOLE job. `_inflight`
            # dedupes identical bytes, not volume, and `spawn` is a bare
            # `create_task` — without a bound, fifty photos in a minute would
            # be fifty concurrent describer calls, each holding a decrypted
            # blob plus its base64 copy against an 8 MiB still ceiling and a
            # 100 MiB video one.
            #
            # Around the whole job rather than around the model call alone: the
            # blob read and the ffmpeg chunking ARE the memory, and a semaphore
            # that let fifty jobs decrypt fifty videos before queueing at the
            # describer would bound the wrong thing.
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
        """One job, inside the concurrency slot and under its own trace root.
        Answers its R-27 state."""
        try:
            # `attached(None)` DETACHES first, and that is the whole of it:
            # `asyncio.create_task` copies the caller's contextvars, so without it
            # this span would be a CHILD of `ingest.media` and hold the ingest trace
            # open for as long as a chunked video read takes. The same one-liner
            # `nora/engagement/pipeline.py` uses for spawned work.
            #
            # DETACHING AND DROPPING ARE TWO DECISIONS. R-76 keeps the traces whose
            # work CAN contain a generation, and every branch below this line is a
            # model call — `MediaInterpreter.describe` for a photo or a clip,
            # `.summarize` for a voice note's transcript — so the span is declared
            # `generation`, not `plumbing`. `attached(None)` keeps it its OWN trace: it
            # does not hold `ingest.media` open.
            with attached(None), span(
                "comprehend",
                **{
                    TRACE_KIND: "generation",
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

        # `lookup`, not `get`: a transient index outage answers `None` from
        # `get` and is indistinguishable from «not read yet», so the job would
        # re-run the describer — on a video, a fresh ten-window read. The
        # availability axis is what makes «I could not check» a third answer.
        found = await self._store.lookup(sha256s=(blob.sha256,))
        if not found.available:
            return self._count(platform, label, "unavailable", "store")
        existing = found.objects.get(blob.sha256)
        if existing is not None and self._already_read(existing, label):
            # Already read — the same meme forwarded five times is one read.
            # NOT counted as `ok`: nothing was comprehended on this pass, and
            # counting it would make the ok rate say the describer is working
            # when it might not have run for days.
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
                    # ALREADY THERE, and this is the default config's own path: with
                    # `comprehension_text_model = ""` the text pass answers
                    # `no_text_describer` every time, and `_already_read` keys on
                    # title/description for a content label, so re-running would
                    # re-write the SAME words on every sighting. They are already
                    # stored; nothing here has anything to add.
                    return status
                # A voice note whose SUMMARY failed still has its words, and
                # those words are the thing the room actually needs. Store the
                # content with no title rather than throwing away a transcript
                # over a missing headline — the transcript is evidence, the
                # title is a convenience.
                await self._store.comprehend(
                    sha256=blob.sha256, title="", description="",
                    content=content, model="",
                )
            return status

        # The model that WROTE THIS TEXT, off the result. `describe_model` is
        # the provenance of the text on the row, and recording the image model
        # against a clip the video describer read is a lie in the one column an
        # operator reads to find out which describer produced what.
        #
        # It comes back WITH the result rather than being derived from the
        # media type, because the answer is not a function of the modality: a
        # voice note's title and description are written by
        # `comprehension_text_model`, not by the audio describer, so deriving
        # it recorded `""` for the one modality whose text has a single named
        # author.
        model = result.model
        provenance = dict(result.provenance or {})
        # THE MODEL THAT ANSWERED, onto the span that was opened without one.
        # Same value that goes in `media_objects.describe_model`, so the trace
        # and the row cannot disagree about which describer produced the text.
        # The description itself does NOT go on the wire: it is model prose
        # ABOUT somebody's photo, and the row plus `nora.media_handle` already
        # re-derives it — the same reasoning `nora/ingest/relevance_gate.py`
        # gives for keeping a room's own words off its span.
        # Plain `annotate()`: this span is the R-76 root a model call can happen
        # under, not a GenAI-dialect generation span.
        # There is no child span for the describe call itself: neither
        # this module (`nora.ingest`) nor `nora.infra.vision.client` may
        # import `nora.agent` for one (the layered-import contract has
        # `nora.agent` above both), and threading a span handle through
        # `MediaInterpreter.describe`'s return would widen a port for a
        # value only the collector reads — the same argument this file makes for
        # keeping usage off `MediaDescription`.
        annotate(**{"nora.media_describe_model": model})
        stored = await self._store.comprehend(
            sha256=blob.sha256, title=result.title, description=result.text,
            content=content, model=model,
            # RETURNED with the result rather than read off the adapter — this
            # job spawns one task per subject, so a video and a photo on one
            # message run two `describe` calls concurrently on one shared
            # interpreter, and stashed state would race.
            provenance=provenance,
        )
        if not stored:
            # THE READ HAPPENED AND NOTHING KEPT IT. Counting `ok` here would be
            # «a tick that wrote nothing reporting ok»: under load the metric says the
            # pipeline is healthy while
            # the index is empty.
            return self._count(platform, label, "unavailable", "store")
        return self._count(platform, label, "ok", "")

    async def _read_transcript(self, subject: Subject) -> MediaDescription:
        """The audio lane. A voice note's `content` is the STT transcript
        `nora/infra/speech.py` produced inline at ingest — no vision call, and no second
        listen: the title and the description come from a cheap text pass over words Nora
        already has.
        """
        if not subject.transcript:
            # STT failed or the note was silent. There is nothing to summarize
            # and nothing to claim (R-27) — never a guessed transcript.
            return MediaDescription(available=False, reason="empty")
        return await self._interpreter.summarize(text=subject.transcript)

    async def _bytes(self, blob: MediaBlob) -> bytes | None:
        """The held bytes, read back through custody's own promise."""
        try:
            return await self._blobs.get(key=blob.sha256) or None
        except Exception:
            log.exception("comprehension could not open blob %s", blob.handle)
            return None

    @staticmethod
    def _already_read(existing: MediaObject, label: str) -> bool:
        """Whether this row still needs the pass THIS label would run."""
        if label in CONTENT_LABELS:
            return bool(existing.title or existing.description)
        return existing.comprehended

    def _count(self, platform: str, label: str, status: str, reason: str) -> Perceived:
        """Count one outcome, onto the metric and the span, and answer it."""
        self._metrics.inc(
            "nora_media_comprehension_total",
            platform=platform, label=label, status=status, reason=reason,
        )
        # THE SAME R-27 ANSWER ONTO THE SPAN. The counter says how many reads
        # ended which way across the deployment; the span says how THIS one
        # did, which is the question an operator holding a handle actually has.
        # A `comprehend` trace that carried only a name would make every
        # outcome — read, already-read, unreadable, blob gone — look identical
        # ("a span with only a name is worse than no span"). Safe on every
        # path: `annotate` is a no-op when no span is current, which is what
        # `_run`'s own error branch is.
        annotate(**{
            "nora.outcome": status,
            "nora.media_comprehension.reason": reason,
        })
        return Perceived(status, reason)
# Retained citation: R-27
# Retained citation: R-76
# Retained citation: R-76
