"""Resolve media from the same row's media_json alone because typed placeholders could import
another room's descriptions. Inject the screen so every transcript reader can apply the same
checks without importing the agent layer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from typing import Literal, Protocol, TypeVar, get_args

from nora.domain.media import (
    CONTENT_LABELS,
    HANDLE_CHARS,
    MediaObject,
    blobs_from_media_json,
    enrich_placeholders,
    label_agrees,
    label_from_media_type,
    media_detail,
    placeholders_in,
    render_placeholder,
    sanitize_description,
    without_media_markers,
)
from nora.domain.models import TranscriptRow, UnattributedRow
from nora.domain.ports import MediaLookup, MediaObjectStore
from nora.domain.sightings import said_beside

log = logging.getLogger("nora.domain.media_join")

# Constrain both row types explicitly so enrichment preserves the caller's type.
Row = TypeVar("Row", TranscriptRow, UnattributedRow)

# What `scan_identifiers` is: text in, the KIND of identifier found, or None.
# Injected rather than imported (module docstring).
Screen = Callable[[str], str | None]

#: Check payer labels at runtime because some callers lack static checks.
JoinPath = Literal[
    "tag", "fire", "dreamer", "cognition", "wake",
    "transcript_read",
    "judge_source",
    "unknown",
]
JOIN_PATHS: tuple[str, ...] = get_args(JoinPath)
#: Who gets the names of the people in a picture. Not `wake`: who is in one wakes nobody.
NAMED_PATHS = frozenset({"tag", "fire", "transcript_read"})

#: Bound each query and batch the rest because a one-pass backfill cannot recover truncated
#: rows.
DEFAULT_QUERY_BLOBS = 200

#: How long one query may take before the join renders the message text.
#: The two slot-held callers pass `[standing] store_timeout_seconds` instead.
DEFAULT_TIMEOUT_SECONDS = 3.0


class JoinMetrics(Protocol):
    """Keep metric calls typed because an unknown counter raises inside enrichment and can strip
    media from the rendered rows.
    """

    def inc(self, name: str, value: float = 1.0, **labels: object) -> None: ...

    def observe(self, name: str, value: float, **labels: object) -> None: ...


class PictureNames(Protocol):
    async def beside(
        self, message_ids: Collection[int], *, chat: tuple[str, str] | None,
    ) -> Mapping[tuple[int, str], str]:
        """What to say in `chat` of who is in these messages' pictures, by message and digest."""
        ...


class MediaJoin:
    """Join each row to its stored readings with a separate render budget per attachment."""

    def __init__(
        self,
        *,
        store: MediaObjectStore,
        screen: Screen,
        metrics: JoinMetrics,
        render_chars: int = 240,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        query_blobs: int = DEFAULT_QUERY_BLOBS,
        names: PictureNames | None = None,
    ) -> None:
        self._names = names
        self._store = store
        self._screen = screen
        self._metrics = metrics
        self._render_chars = render_chars
        self._timeout = timeout_seconds
        self._query_blobs = max(1, query_blobs)

    async def enrich(
        self, rows: Sequence[Row], *, path: JoinPath = "unknown",
        chat: tuple[str, str] | None = None,
    ) -> tuple[Row, ...]:
        """Count lookup failures and preserve the turn even with a thinner prompt. Separate
        replay cost from live traffic because backfill would saturate the latency histogram.
        `chat`: the platform and conversation Nora speaks in, which may be told who is in a
        picture; without one nobody is named.
        """
        try:
            return await self._enrich(rows, path=path, chat=chat)
        except Exception:
            log.exception("media join failed; rendering the message text")
            self._count(path, "unavailable", "error")
            return tuple(_without_media(row, frozenset(shas_in(row.media_json))) for row in rows)

    async def _enrich(
        self, rows: Sequence[Row], *, path: str, chat: tuple[str, str] | None,
    ) -> tuple[Row, ...]:
        scoped = getattr(self._store, "for_audience", None)
        by_unit: dict[str | None, list[int]] = {}
        for index, row in enumerate(rows):
            by_unit.setdefault(row.unit, []).append(index)
        result = list(rows)
        for unit, positions in by_unit.items():
            store = scoped(unit) if scoped is not None and unit is not None else self._store
            rendered = await self._enrich_scope(
                [rows[i] for i in positions], store=store, path=path, chat=chat,
            )
            for index, row in zip(positions, rendered, strict=True):
                result[index] = row
        return tuple(result)

    async def _enrich_scope(
        self, rows: Sequence[Row], *, store: MediaObjectStore, path: str,
        chat: tuple[str, str] | None,
    ) -> tuple[Row, ...]:
        # sha256 -> handle, from `media_json` ONLY (see the module docstring).
        wanted: dict[str, str] = {}
        for row in rows:
            for sha in shas_in(row.media_json):
                wanted[sha] = sha[:HANDLE_CHARS]
        if not wanted:
            return tuple(rows)
        # Trust recorded types before body labels because a forged voice-note placeholder could
        # change how content renders.
        claimed: dict[str, str] = {}
        for row in rows:
            for label, handle in placeholders_in(row.body or ""):
                claimed[handle] = label

        started = time.perf_counter()
        shas = tuple(wanted)
        objects: dict[str, MediaObject] = {}
        revoked: set[str] = set()
        # Batched, and every blob is asked about (`DEFAULT_QUERY_BLOBS`).
        for start in range(0, len(shas), self._query_blobs):
            found = await self._lookup(store, shas[start:start + self._query_blobs])
            if not found.available:
                # Preserve text and report unavailable when visibility cannot be established.
                self._count(path, "unavailable", found.reason or "store")
                return tuple(_without_media(row, frozenset(shas)) for row in rows)
            objects.update(found.objects)
            revoked.update(found.revoked)

        details: dict[str, str] = {}
        for sha, handle in wanted.items():
            obj = objects.get(sha)
            if obj is None or not obj.comprehended:
                continue
            record_label = label_from_media_type(obj.media_type)
            asked = claimed.get(handle, "")
            label = asked if label_agrees(asked, obj.media_type) else record_label
            detail = media_detail(
                label=label, title=obj.title, description=obj.description,
                content=obj.content,
            )
            clip = 0 if label in CONTENT_LABELS else self._render_chars
            detail = sanitize_description(detail, max_chars=clip)
            caveat = sanitize_description(obj.caveat)
            if caveat:
                detail = f"{detail} {caveat}".strip()
            if not detail:
                continue
            kind = self._screen(detail)
            if kind is not None:
                log.warning(
                    "a media comprehension would have carried a %s identifier "
                    "— rendering the bare handle", kind,
                )
                self._metrics.inc("nora_egress_blocks_total", kind=kind)
                continue
            details[handle] = detail
        # The cost, measured where it is paid and labelled by who paid it.
        # Observed only when the join actually ran, so a window with no media
        # never dilutes it.
        self._metrics.observe(
            "nora_media_join_seconds", time.perf_counter() - started, path=path)
        # `len(wanted)`, the true count, so the histogram can size
        # `DEFAULT_QUERY_BLOBS`.
        self._metrics.observe("nora_media_blobs_joined", len(wanted), path=path)
        self._count(path, "ok" if details else "nothing_found", "")
        held = frozenset(revoked)
        who = await self._who(rows, chat) if path in NAMED_PATHS else {}
        return tuple(_with_details(_without_media(row, held), details, who) for row in rows)

    async def _who(
        self, rows: Sequence[Row], chat: tuple[str, str] | None,
    ) -> Mapping[tuple[int, str], str]:
        """What to say of who is in each row's pictures: a failed read is never nobody."""
        if self._names is None:
            return {}
        sent = {row.id for row in rows if shas_in(row.media_json)}
        try:
            async with asyncio.timeout(self._timeout):
                said = await self._names.beside(sorted(sent), chat=chat)
        except Exception as exc:  # noqa: BLE001 - the message may name a person
            log.warning("media join: who is in the pictures was not read: %s", type(exc).__name__)
            self._metrics.inc("nora_errors_total", stage="recognition")
            return {(row.id, sha): said_beside((), looked=False) for row in rows
                    for sha in shas_in(row.media_json, "image/")}
        return {key: sanitize_description(text) for key, text in said.items()}

    async def _lookup(self, store: MediaObjectStore, shas: tuple[str, ...]) -> MediaLookup:
        """Bound lookup time because a hung query can consume the entire reply deadline."""
        return await asyncio.wait_for(
            store.lookup(sha256s=shas), timeout=self._timeout,
        )

    def _count(self, path: str, status: str, reason: str) -> None:
        # The runtime half of the vocabulary check. `Metrics.inc` would take
        # any string, and some call sites are in packages `make gate`'s mypy
        # does not cover, so a typo'd label would render as its own series.
        if path not in JOIN_PATHS:
            log.error("media join: unknown path label %r", path)
            path = "unknown"
        self._metrics.inc(
            "nora_media_join_total", path=path, status=status, reason=reason)


def _with_details(
    row: Row, details: Mapping[str, str], who: Mapping[tuple[int, str], str],
) -> Row:
    """The row with, in each marker of its own media, the reading and then who is in it."""
    beside = {}
    for sha in shas_in(row.media_json):
        handle = sha[:HANDLE_CHARS]
        said = [details.get(handle, "").rstrip(), who.get((row.id, sha), "")]
        if any(said):
            beside[handle] = (" " if said[0].endswith((".", "!", "?")) else ". ").join(
                filter(None, said)) if said[1] else details[handle]
    if not beside:
        return row
    return replace(row, body=enrich_placeholders(
        body_with_custody_slots(row.body or "", row.media_json), beside))


def _without_media(row: Row, withheld: frozenset[str]) -> Row:
    revoked = withheld.intersection(shas_in(row.media_json))
    if not revoked:
        return row
    # Custody ties marker removal to this specific message.
    items = [item for item in json.loads(row.media_json or "[]")
             if not isinstance(item, dict) or str(item.get("sha256", "")) not in revoked]
    kept = json.dumps(items) if items else None
    body = without_media_markers(row.body, revoked)
    if isinstance(row, UnattributedRow):
        return replace(row, body=body, media_json=kept)
    if (edit := row.edit) is not None and edit.was is not None:
        first = without_media_markers(edit.was, revoked)
        return replace(row, body=body, media_json=kept, edit=replace(edit, was=first))
    return replace(row, body=body, media_json=kept)


def shas_in(media_json: str | None, kind: str = "") -> tuple[str, ...]:
    """Share attachment parsing with memory indexing. Malformed JSON yields no hashes so bare
    handles can still render. `kind`: only those whose recorded type begins so.
    """
    if not media_json:
        return ()
    try:
        blobs = json.loads(media_json)
    except (ValueError, TypeError):
        return ()
    if not isinstance(blobs, list):
        return ()
    out = []
    for blob in blobs:
        if isinstance(blob, dict):
            sha = str(blob.get("sha256", ""))
            if sha and str(blob.get("media_type") or "").startswith(kind):
                out.append(sha)
    return tuple(out)


def body_with_custody_slots(body: str, media_json: str | None) -> str:
    """Restore missing attachment slots only from this row's custody. Never infer voice, sticker
    or filename type. Leave missing covers alone because they are read on demand.
    """
    try:
        blobs = blobs_from_media_json(media_json)
    except (TypeError, ValueError, OverflowError):
        return body
    present = {handle for _, handle in placeholders_in(body)}
    slots = []
    for blob in blobs:
        sha = blob.sha256
        if (blob.role or len(sha) != 64
                or any(c not in "0123456789abcdef" for c in sha)
                or blob.handle in present):
            continue
        slots.append(render_placeholder(label_from_media_type(blob.media_type), blob.handle))
        present.add(blob.handle)
    return " ".join([body, *slots]).strip() if slots else body
