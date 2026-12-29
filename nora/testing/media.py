"""In-memory doubles for media custody, descriptions, interpretation, and transcription."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace

from nora.domain.media import (
    MediaBlob,
    MediaBytes,
    MediaObject,
    MediaRef,
    VideoReadingKey,
)
from nora.domain.ports import (
    MediaDescription,
    MediaLookup,
    SttResult,
)
from nora.testing.blobs import FakeBlobStore as FakeBlobStore
from nora.testing.documents import FakeDocumentStore as FakeDocumentStore


class FakeMediaSource:
    """Require a real reference so incorrect requests miss. Distinguish unknown keys, missing IDs
    and oversized data. Use a separate outage switch because no ID denotes daemon failure."""

    platform = "signal"

    def __init__(
        self,
        blobs: dict[str, bytes] | None = None,
        *,
        unavailable: bool = False,
        max_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        self.blobs = dict(blobs or {})
        self.unavailable = unavailable
        self.fetched: list[str] = []
        self._max_bytes = max_bytes

    async def fetch(self, *, ref: MediaRef) -> MediaBytes:
        # Key recording and lookup by sticker token or attachment ID so misrouted sticker requests
        # fail and skipped calls remain observable.
        key = ref.fetch_token or ref.platform_id
        if not key:
            return MediaBytes(available=False, reason="no_id")
        if ref.size is not None and ref.size > self._max_bytes:
            return MediaBytes(available=False, reason="too_large")
        self.fetched.append(key)
        if self.unavailable:
            return MediaBytes(available=False, reason="unreachable")
        data = self.blobs.get(key)
        if data is None:
            return MediaBytes(available=False, reason="not_found")
        if len(data) > self._max_bytes:
            return MediaBytes(available=False, reason="too_large")
        return MediaBytes(available=True, data=data)


class FakeMediaDescriptionStore:
    """Key both cache levels like SQL so wrong keys cannot pass deduplication checks. During outages
    both reads miss and remember absorbs failures."""

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.index: dict[tuple[str, str], MediaBlob] = {}
        self.descriptions: dict[str, str] = {}
        self.resolved: list[tuple[str, str]] = []
        self.described: list[str] = []
        self.remembered: list[tuple[str, str, str]] = []
        # The `model` each `remember` carried, in call order. `media_fetch` must
        # thread the REAL configured describer name into the durable row rather
        # than hardcode one, and only a store that records it can prove that.
        self.remembered_models: list[str] = []

    async def resolve(self, *, platform: str, token: str) -> MediaBlob | None:
        self.resolved.append((platform, token))
        if self.unavailable:
            return None
        return self.index.get((platform, token))

    async def describe(self, *, sha256: str) -> str | None:
        self.described.append(sha256)
        if self.unavailable:
            return None
        description = self.descriptions.get(sha256)
        # Empty descriptions mark index placeholders before vision runs. Treat them as misses so
        # they cannot suppress description.
        return description if description else None

    async def remember(
        self, *, platform: str, token: str, blob: MediaBlob,
        description: str, model: str,
    ) -> None:
        self.remembered.append((platform, token, blob.sha256))
        self.remembered_models.append(model)
        if self.unavailable:
            return
        self.index[(platform, token)] = blob
        self.descriptions[blob.sha256] = description


class FakeVideoReadingStore:
    """Use the whole key so geometry or model mismatches miss. Outages produce read misses and
    ignored writes."""

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.readings: dict[VideoReadingKey, str] = {}
        self.gets: list[VideoReadingKey] = []
        self.puts: list[tuple[VideoReadingKey, str]] = []

    async def get(self, *, key: VideoReadingKey) -> str | None:
        self.gets.append(key)
        if self.unavailable:
            return None
        return self.readings.get(key) or None

    async def put(self, *, key: VideoReadingKey, reading: str) -> None:
        self.puts.append((key, reading))
        if self.unavailable or not reading:
            return
        self.readings[key] = reading


class FakeMediaObjectStore:
    """Mirror SQL source filtering and case-insensitive matching of every word, including JSON
    provenance keys. Empty queries and prefix collisions return bounded newest hits. Record every
    save. Outages yield false saves and empty reads for tools to treat as unavailable."""

    def __init__(self, objs: Sequence[MediaObject] = (), *, fail: bool = False) -> None:
        self.objs: dict[str, MediaObject] = {}
        self.saved: list[MediaObject] = []
        self.comprehended: list[tuple[str, str, str, str, str]] = []
        self.fail = fail
        for obj in objs:
            self.objs.setdefault(obj.sha256, obj)

    def _newest_first(self, rows: Sequence[MediaObject]) -> list[MediaObject]:
        return sorted(rows, key=lambda o: o.created_at_ms, reverse=True)

    async def save(self, *, obj: MediaObject) -> bool:
        """Preserve first source except for comprehension shells with empty type and zero creation
        time. Repair custody without overwriting earlier comprehension."""
        if self.fail:
            return False
        self.saved.append(obj)
        row = self.objs.get(obj.sha256)
        if row is None:
            self.objs[obj.sha256] = obj
            return True
        if row.media_type == "" and row.created_at_ms == 0:
            merged = dict(row.provenance or {})
            merged.update(obj.provenance or {})
            self.objs[obj.sha256] = replace(
                obj, title=row.title, description=row.description,
                content=row.content, describe_model=row.describe_model,
                provenance=merged,
            )
        return True

    async def comprehend(
        self, *, sha256: str, title: str, description: str, content: str,
        model: str, provenance: dict[str, object] | None = None,
    ) -> bool:
        """Create a shell if spawned comprehension beats custody. Merge provenance so generated
        media retains its origin. Preserve source and creation time on conflict."""
        if self.fail:
            return False
        self.comprehended.append((sha256, title, description, content, model))
        row = self.objs.get(sha256)
        merged = dict((row.provenance if row else None) or {})
        merged.update(provenance or {})
        if row is None:
            self.objs[sha256] = MediaObject(
                sha256=sha256, media_type="", size=0, source="inbound",
                title=title, description=description, content=content,
                describe_model=model or None, provenance=merged, created_at_ms=0,
            )
            return True
        # Preserve stored fields on empty input because a repeated content-only voice note must not
        # erase its title.
        self.objs[sha256] = replace(
            row,
            title=title or row.title,
            description=description or row.description,
            content=content or row.content,
            # Follow the model field because custody sends content without a model and video can
            # lack description. Neither should erase model provenance.
            describe_model=(model or None) or row.describe_model,
            provenance=merged,
        )
        return True

    async def search(
        self, *, query: str, limit: int = 20, sources: tuple[str, ...] = (),
        since_ms: int = 0,
    ) -> tuple[MediaObject, ...]:
        found = await self.lookup_search(
            query=query, limit=limit, sources=sources, since_ms=since_ms,
        )
        return tuple(found.objects.values())

    async def lookup_search(
        self, *, query: str, limit: int = 20, sources: tuple[str, ...] = (),
        since_ms: int = 0,
    ) -> MediaLookup:
        """Mirrors `SqlMediaObjectStore.lookup_search`: `fail=True` is
        `available=False` with no objects, never an empty success."""
        if self.fail:
            return MediaLookup(available=False, reason="store")
        words = [w.casefold() for w in query.split() if w]
        pool = self._newest_first(list(self.objs.values()))
        if sources:
            pool = [o for o in pool if o.source in sources]
        if since_ms > 0:
            pool = [o for o in pool if o.created_at_ms >= since_ms]
        if words:
            def matches(o: MediaObject) -> bool:
                # Search title, content, description and provenance because one model pass populates
                # all three text fields and SQL matches them all.
                haystacks = (
                    o.title.casefold(), o.description.casefold(),
                    o.content.casefold(),
                    json.dumps(o.provenance or {}).casefold(),
                )
                return all(any(w in h for h in haystacks) for w in words)
            pool = [o for o in pool if matches(o)]
        return MediaLookup(available=True, objects={o.sha256: o for o in pool[:limit]})

    async def get(self, *, sha256: str) -> MediaObject | None:
        if self.fail:
            return None
        return self.objs.get(sha256)

    async def lookup(self, *, sha256s: tuple[str, ...]) -> MediaLookup:
        """Unlike get, expose failed reads as unavailable with no objects so the render join can
        distinguish outages from misses."""
        if not sha256s:
            # Check empty input first. No hashes means no query, which cannot fail even during an
            # outage.
            return MediaLookup(available=True, objects={})
        if self.fail:
            return MediaLookup(available=False, reason="store")
        return MediaLookup(
            available=True,
            objects={s: self.objs[s] for s in sha256s if s in self.objs},
        )

    async def by_prefix(self, *, handle: str, limit: int = 100) -> tuple[MediaObject, ...]:
        if self.fail:
            return ()
        hits = [o for o in self.objs.values() if o.sha256.startswith(handle)]
        return tuple(self._newest_first(hits)[:limit])

    async def lookup_prefix(self, *, handle: str, limit: int = 100) -> MediaLookup:
        """Mirrors `SqlMediaObjectStore.lookup_prefix`: `fail=True` is
        `available=False` with no objects, never an empty success."""
        if self.fail:
            return MediaLookup(available=False, reason="store")
        hits = [o for o in self.objs.values() if o.sha256.startswith(handle)]
        return MediaLookup(available=True,
                           objects={o.sha256: o for o in self._newest_first(hits)[:limit]})




class FakeMediaInterpreter:
    """Record even refused requests. Reject unsupported formats and empty bytes before availability
    checks. Blank transcripts cannot support summaries. Return all three fields together to
    expose incomplete persistence."""

    def __init__(self, text: str = "a cartoon cat", *, available: bool = True,
                 reason: str = "", title: str = "a cat",
                 content: str = "") -> None:
        self.text = text
        self.title = title
        self.content = content
        self.available = available
        self.reason = reason
        self.calls: list[tuple[str, int]] = []
        self.labels: list[str] = []
        self.contexts: list[str] = []
        self.summarized: list[str] = []
        self.model = "fake-vision"
        self.text_model = "fake-text"

    async def describe(
        self, *, data: bytes, media_type: str, label: str = "", context: str = "",
    ) -> MediaDescription:
        self.calls.append((media_type, len(data)))
        self.labels.append(label)
        self.contexts.append(context)
        top = media_type.partition("/")[0].lower()
        if top not in ("image", "video", "audio") or not data:
            return MediaDescription(available=False, reason="unsupported_format")
        if not self.available:
            return MediaDescription(available=False, reason=self.reason or "vision")
        if not (self.title or self.text or self.content):
            # A successful HTTP response with no readable fields is a failed answer. Treating it as
            # a blank image would cache empty comprehension.
            return MediaDescription(available=False, reason="empty")
        return MediaDescription(
            available=True, title=self.title, text=self.text,
            content=self.content, model=self.model,
        )

    async def summarize(self, *, text: str) -> MediaDescription:
        self.summarized.append(text)
        if not text.strip():
            return MediaDescription(available=False, reason="empty")
        if not self.available:
            return MediaDescription(available=False, reason=self.reason or "vision")
        if not (self.title or self.text):
            return MediaDescription(available=False, reason="empty")
        # Report a separate text model because voice headlines are generated from transcripts rather
        # than media bytes.
        return MediaDescription(
            available=True, title=self.title, text=self.text,
            model=self.text_model,
        )


class FakeTranscriber:
    """Record calls to verify voice-only routing. Reject known non-audio types before availability
    checks and allow unresolved empty types as SenseVoice does."""

    def __init__(self, text: str = "喂你今日得唔得閒啊", *, available: bool = True,
                 reason: str = "") -> None:
        self.text = text
        self.available = available
        self.reason = reason
        self.calls: list[tuple[bytes, str, str]] = []

    async def transcribe(self, *, data: bytes, media_type: str, language: str = "") -> SttResult:
        if media_type and not media_type.startswith("audio/"):
            return SttResult(available=False, reason="unsupported")
        self.calls.append((data, media_type, language))
        if not self.available:
            return SttResult(available=False, reason=self.reason or "error")
        return SttResult(available=True, text=self.text)
