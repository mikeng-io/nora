"""Acquire bytes before audit so stored media handles promise retrievable content. A failed
attachment keeps the parser's bare label, counted, never claimed. The body carries only a label and
a handle; descriptions and transcripts join at render, where the identifier screen runs."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

from nora.domain.media import (
    COVER_ROLE,
    MediaBlob,
    MediaObject,
    MediaRef,
    body_with_handles,
    ground_media_type,
    label_for,
    resolve_media_type,
)
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import BlobStore, MediaObjectStore, MediaSource, Transcriber
from nora.ingest.comprehension import MediaComprehension, Subject
from nora.ingest.exif import strip_exif
from nora.ingest.stickers import StickerReader
from nora.platform.registry import MediaSourceRegistry

log = logging.getLogger("nora.ingest.media")


async def run(
    *,
    message: NormalizedMessage,
    sources: MediaSourceRegistry | None,
    blobs: BlobStore | None,
    media_store: MediaObjectStore | None = None,
    metrics: Any,
    stickers: StickerReader | None = None,
    transcriber: Transcriber | None = None,
    comprehension: MediaComprehension | None = None,
    person: PersonRef | None = None,
    language: str = "",
) -> NormalizedMessage:
    """Retain the message on attachment failures; never raises. Missing custody dependencies count
    as not_configured. A voice transcript is stored even when comprehension is off."""
    if not message.media:
        return message
    for ref in message.media:
        metrics.inc(
            "nora_media_attachments_total",
            platform=message.platform,
            label=label_for(ref),
        )
    source = sources.for_platform(message.platform) if sources is not None else None
    if source is None or blobs is None:
        # `not_configured` when custody is off entirely; `not_supported` when custody is on but THIS
        # platform brought no fetcher. Two different things to go fix, so two labels.
        status = "not_configured" if sources is None or blobs is None else "not_supported"
        _count(metrics, platform=message.platform, status=status, n=len(message.media))
        return message

    held: list[MediaBlob] = []
    handles: list[str] = []
    subjects: list[Subject] = []
    for ref in message.media:
        if ref.sticker and stickers is not None:
            # Use stable sticker identity before fetching to avoid repeated downloads.
            outcome = await stickers.read(
                platform=message.platform, ref=ref, source=source
            )
            blob, raw = outcome.blob, ""
            _count(metrics, platform=message.platform,
                   status="stored" if blob else (outcome.reason or "unavailable"))
            # Count custody success separately from the deduplication level.
            metrics.inc(
                "nora_sticker_descriptions_total",
                platform=message.platform,
                status="ok" if blob else (outcome.reason or "unavailable"),
                level=outcome.level,
            )
        else:
            taken = await _take(ref=ref, source=source, blobs=blobs, metrics=metrics,
                                platform=message.platform)
            blob = taken[0] if taken is not None else None
            raw = ""
            # Transcribe voice notes before audit because the words are part of the message. The
            # parser's voice-note flag gates it, not audio/*, so a song stays a bare handle.
            if taken is not None and ref.voice_note and transcriber is not None:
                # Reuse custody plaintext: no second fetch, and no store re-read that could fail on
                # a disk or decrypt error.
                blob, plaintext = taken
                # Count local speech recognition separately from model generations. The summary pass
                # owns the model trace.
                stt_outcome = await transcriber.transcribe(
                    data=plaintext, media_type=blob.media_type, language=language,
                )
                if stt_outcome.available:
                    raw = stt_outcome.text
                    metrics.inc(
                        "nora_speech_transcriptions_total",
                        platform=message.platform, status="ok",
                    )
                else:
                    metrics.inc(
                        "nora_speech_transcriptions_total",
                        platform=message.platform,
                        status=stt_outcome.reason or "unavailable",
                    )
        # Record cover status because later fetches rely on stored metadata to distinguish a still
        # from the full item.
        if blob and label_for(ref) == "cover image":
            blob = replace(blob, role=COVER_ROLE)
        # Keep an empty slot for each failure so placeholder indices stay aligned.
        handles.append(blob.handle if blob else "")
        if blob:
            held.append(blob)
            # Schedule only held bytes. Keep on-demand thumbnails unread until requested so an
            # untagged share does not run vision.
            if not ref.on_demand:
                subjects.append(Subject(
                    blob=blob, label=label_for(ref), transcript=raw,
                ))
            # Index inbound custody without overwriting existing provenance on conflict. A failed
            # index write costs the entry, never the message.
            if not (ref.sticker and stickers is not None):
                try:
                    if media_store is not None:
                        await media_store.save(obj=MediaObject(
                            sha256=blob.sha256, media_type=blob.media_type,
                            size=blob.size, source="inbound",
                            description="", describe_model=None,
                            provenance={
                                "platform": message.platform,
                                "conversation_id": message.conversation_id,
                                "sender_id": message.sender_id,
                            },
                            created_at_ms=message.timestamp,
                        ))
                except Exception:
                    log.exception("media ingest: media_objects save failed")

            # Persist voice content inline because transcription is complete before any summary
            # call.
            if raw and ref.voice_note and media_store is not None:
                try:
                    await media_store.comprehend(
                        sha256=blob.sha256, title="", description="",
                        content=raw, model="",
                    )
                except Exception:
                    log.exception("media ingest: voice transcript write failed")

    labels = tuple(label_for(ref) for ref in message.media)

    # After custody, and before audit so a recorded picture is never one nobody will read.
    if comprehension is not None and subjects:
        await comprehension.schedule(
            subjects=tuple(subjects), platform=message.platform,
            conversation_id=message.conversation_id, person=person,
            timestamp=message.timestamp,
        )

    return replace(
        message,
        body=body_with_handles(message.body, labels, tuple(handles)),
        media_blobs=tuple(held),
    )


async def _take(
    *,
    ref: MediaRef,
    source: MediaSource,
    blobs: BlobStore,
    metrics: Any,
    platform: str,
) -> tuple[MediaBlob, bytes] | None:
    """Return held plaintext for reuse or None with a counted failure reason."""
    fetched = await source.fetch(ref=ref)
    if not fetched.available:
        _count(metrics, platform=platform, status=fetched.reason or "unavailable")
        return None
    # Resolve type before hashing because it determines whether metadata must be stripped.
    media_type = resolve_media_type(declared=ref.media_type, filename=ref.filename)
    # Resolve wildcard subtypes here because this is the first stage with access to the bytes.
    media_type = ground_media_type(declared=media_type, data=fetched.data)
    # Strip metadata before hashing so the digest identifies the exact sanitized bytes stored.
    plaintext = await asyncio.to_thread(strip_exif, fetched.data, media_type)
    try:
        key = await blobs.put(data=plaintext)
    except Exception:
        # The blob store is the disk. A full or read-only volume must cost the
        # attachment and not the message — the row still records that something
        # arrived, and this counter is what says custody is broken.
        log.exception("blob store refused %d bytes; recording without custody", len(plaintext))
        _count(metrics, platform=platform, status="store_failed")
        return None
    _count(metrics, platform=platform, status="stored")
    blob = MediaBlob(
        sha256=key,
        media_type=media_type,
        # MEASURED from what is HELD — the stripped plaintext, the same bytes
        # `get` returns — not the platform's claim and not the pre-strip length.
        size=len(plaintext),
        filename=ref.filename,
    )
    return blob, plaintext


def _count(metrics: Any, *, platform: str, status: str, n: int = 1) -> None:
    metrics.inc("nora_media_custody_total", n, platform=platform, status=status)
