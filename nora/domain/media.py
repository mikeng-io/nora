"""Separate transport metadata from custody established by hashing the bytes. Keep filenames in
the record and out of prompts. MIME alone cannot establish a voice note or sticker.
"""

from __future__ import annotations

import json
import mimetypes
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from nora.domain.rollup import room_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    from nora.domain.ports import MediaLookup, MediaObjectStore, RecordStore

# Short hashes save prompt space. Refuse collisions rather than choosing the wrong bytes.
HANDLE_CHARS = 6


@dataclass(frozen=True)
class GifCandidate:
    """A provider-described reaction GIF that may be selected within one turn."""

    provider: str
    id: str
    title: str
    alt_text: str
    tags: tuple[str, ...]
    rating: str

    @property
    def described(self) -> bool:
        return bool(self.title or self.alt_text or self.tags)

# RFC 6838 §4.2's registered top-level types. Written out rather than inferred
# so an unrecognised `type/` — which is malformed, not merely unknown — is
# visible as such instead of silently becoming a label.
_TOP_LEVEL_TYPES = frozenset({
    "application", "audio", "example", "font", "image",
    "message", "model", "multipart", "text", "video",
})

# Split labels only where readers can treat media differently.
_BY_TOP_LEVEL = {
    "image": "image",
    "video": "video",
    "audio": "audio",
    "text": "document",
}

# Subtypes of `application/` that are documents in the sense a human means it.
# Deliberately short: the point is to separate "a thing somebody wrote" from
# "an opaque blob", not to enumerate office formats.
_DOCUMENT_SUBTYPES = frozenset({
    "pdf", "rtf", "msword", "epub+zip", "json", "xml",
    "vnd.openxmlformats-officedocument.wordprocessingml.document",
    "vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "vnd.openxmlformats-officedocument.presentationml.presentation",
    "vnd.oasis.opendocument.text", "vnd.oasis.opendocument.spreadsheet",
})

# Keep covers distinct because a single preview frame cannot stand for a shared reel.
LABELS = frozenset({
    "image", "cover image", "video", "audio", "voice note", "document", "file",
    "sticker",
})

#: `MediaBlob.role` for the still picture a shared item arrived with. The only
#: role there is; an absent role is an ordinary attachment somebody sent.
COVER_ROLE = "cover"
#: Where an edit changes the words alone and every file stays, whatever its envelope names: what
#: Signal's own apps do with one, and all that WhatsApp and Instagram let a sender edit.
FILES_STAY = frozenset({"signal", "whatsapp", "instagram"})


@dataclass(frozen=True)
class MediaRef:
    """Platform metadata alone proves neither custody nor byte count. Keep daemon handles
    private.
    """

    platform_id: str
    media_type: str = ""
    filename: str | None = None
    size: int | None = None
    voice_note: bool = False
    # Stickers need a separate flag because photos can share their MIME type and Signal can omit
    # it.
    sticker: bool = False
    # Opaque adapter handle for otherwise unaddressable media. Keep it out of prompts and normal
    # logs.
    fetch_token: str = ""
    # Skip automatic reading for previews but retain custody. Mark the sighting because
    # identical bytes sent directly deserve a fresh read.
    on_demand: bool = False


@dataclass(frozen=True)
class MediaBlob:
    """Bytes held under a content hash. Preserve the original filename for records only."""

    sha256: str
    media_type: str
    size: int
    filename: str | None = None
    # An empty role marks a direct attachment. Persist cover status per sighting because the
    # same bytes can later arrive as a photo.
    role: str = ""
    # As it is meant to be seen, upright; None where nobody measured it.
    width: int | None = None
    height: int | None = None

    @property
    def handle(self) -> str:
        return self.sha256[:HANDLE_CHARS]


@dataclass(frozen=True)
class SentFile:
    """A file somebody sent in the portal. `kept` is what they sent, for them alone; `read` is
    what Nora has of it: the same bytes, of a picture its clean copy, or nothing."""

    kept: MediaBlob
    read: MediaBlob | None


@dataclass(frozen=True)
class MediaObject:
    """An index entry can have an empty title, description and content until comprehension runs."""

    sha256: str
    media_type: str
    size: int
    source: str
    description: str
    provenance: dict[str, object] | None = None
    describe_model: str | None = None
    created_at_ms: int = 0
    # Defaulted, so a construction site that has read nothing (the ingest
    # index write, `image_create`) yields the honest "not comprehended yet"
    # row.
    title: str = ""
    content: str = ""

    @property
    def handle(self) -> str:
        return self.sha256[:HANDLE_CHARS]

    @property
    def caveat(self) -> str:
        """Keep coverage separate because merging it with the description hides what the reader
        missed.
        """
        return str((self.provenance or {}).get("media_caveat", ""))

    @property
    def comprehended(self) -> bool:
        """Require evidence of comprehension because storing bytes creates an index entry before
        any reading.
        """
        return bool(self.title or self.description or self.content)

    @property
    def reading_given_up(self) -> bool:
        """Whether reading it ended without a reading, unlike one nobody has read yet."""
        mark = (self.provenance or {}).get("reading")
        return isinstance(mark, dict) and mark.get("state") == "gave_up"

    # Generated-media accessors return null equivalents for objects that were not generated.
    @property
    def prompt(self) -> str:
        return str((self.provenance or {}).get("prompt", ""))

    @property
    def provider(self) -> str:
        return str((self.provenance or {}).get("provider", ""))

    @property
    def model(self) -> str:
        return str((self.provenance or {}).get("model", ""))

    @property
    def aspect_ratio(self) -> str | None:
        v = (self.provenance or {}).get("aspect_ratio")
        return None if v is None else str(v)

    @property
    def platform(self) -> str:
        return str((self.provenance or {}).get("platform", ""))

    @property
    def conversation_id(self) -> str:
        return str((self.provenance or {}).get("conversation_id", ""))

    @property
    def room(self) -> str | None:
        """The room it was made or fetched in, as the source of a record is written; None where
        its provenance names none."""
        prov = self.provenance or {}
        platform, conversation_id = prov.get("platform"), prov.get("conversation_id")
        if not (platform and conversation_id):
            return None
        return room_key(str(platform), str(conversation_id))


@dataclass(frozen=True)
class MediaBytes:
    """False availability signals a failed fetch because empty bytes alone can mean a successful
    zero-length file. Reserve the reason for logs and metrics.
    """

    available: bool
    data: bytes = b""
    reason: str = ""


def parse_media_type(raw: str) -> tuple[str, str]:
    """Parse registered MIME components or return two empty strings so invented types cannot
    produce labels.
    """
    if not raw:
        return ("", "")
    essence = str(raw).split(";", 1)[0].strip().lower()
    if essence.count("/") != 1:
        return ("", "")
    top, subtype = essence.split("/", 1)
    if top not in _TOP_LEVEL_TYPES or not subtype:
        return ("", "")
    return (top, subtype)


def resolve_media_type(*, declared: str, filename: str | None) -> str:
    """Prefer declared types and use filename extensions last because senders control them."""
    top, subtype = parse_media_type(declared)
    if top:
        return f"{top}/{subtype}"
    if filename:
        guessed, _ = mimetypes.guess_type(filename)
        top, subtype = parse_media_type(guessed or "")
        if top:
            return f"{top}/{subtype}"
    return ""


def sniff_media_type(data: bytes) -> str:
    """Read known container signatures because platforms can omit sticker types. An empty string
    means no signature matched.
    """
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[4:8] == b"ftyp":
        # Inspect the brand because audio and video share the ISO base container.
        return "audio/mp4" if data[8:11] in (b"M4A", b"M4B") else "video/mp4"
    return ""


#: What a picture's bytes hold where a camera or an editor wrote notes, which may say where it was
#: taken, by the type its own beginning proves. A clean one can hold a short mark by chance.
PICTURE_NOTES: Mapping[str, tuple[bytes, ...]] = {
    "image/jpeg": (b"Exif\x00\x00", b"http://ns.adobe.com/", b"Photoshop 3.0"),
    "image/png": (b"eXIf", b"XML:com.adobe.xmp", b"Raw profile type", b"exif:"),
    "image/webp": (b"EXIF", b"XMP "),
    "image/gif": (b"XMP DataXMP",),
}

#: Endings that name a picture or a video, whatever type its sender's app gave it.
PICTURE_ENDINGS = (
    "jpg", "jpeg", "jpe", "jfif", "png", "gif", "webp", "heic", "heif", "avif", "tif", "tiff",
    "bmp", "dng", "cr2", "cr3", "nef", "arw", "raf", "orf", "rw2",
    "mp4", "m4v", "mov", "qt", "avi", "mkv", "webm", "3gp", "3g2", "mts", "m2ts", "mpg", "mpeg",
)


def is_sent_file(blob: MediaBlob) -> bool:
    """Whether what a message carried is a file: neither a picture nor a video, by its type or
    its name. An SVG is a drawing's source, so it is one."""
    top, subtype = parse_media_type(blob.media_type)
    ending = (blob.filename or "").strip().lower().rpartition(".")
    return (top not in ("image", "video") or subtype == "svg+xml") and not (
        ending[1] and ending[2] in PICTURE_ENDINGS)


def is_sent_picture(blob: MediaBlob, body: str) -> bool:
    """Whether what a message of `body` carried is a picture or a video somebody sent, by its type
    alone: no sticker, and not the cover a shared link came with."""
    top, subtype = parse_media_type(blob.media_type)
    return (top in ("image", "video") and subtype != "svg+xml" and blob.role != COVER_ROLE
            and ("sticker", blob.handle) not in placeholders_in(body))


def ground_media_type(*, declared: str, data: bytes) -> str:
    """Refine wildcards only with matching top-level byte evidence. Preserve an uncertain
    subtype rather than guessing.
    """
    top, subtype = parse_media_type(declared)
    if subtype != "*":
        return declared
    sniffed_top, sniffed_subtype = parse_media_type(sniff_media_type(data))
    if not sniffed_top or sniffed_top != top:
        return declared
    return f"{sniffed_top}/{sniffed_subtype}"


#: `MediaObject.source` of a picture Nora kept from her computer
#: (`computer_export(to="keep")`): made by her, like `generated`, and
#: born in one room, which its provenance names.
COMPUTER_MEDIA_SOURCE = "computer"

#: `MediaObject.source` of a member's social item's media, kept by the social
#: stream's poller: born in no room, so no room-scoped read finds it; its
#: provenance names the network, the item and its kind.
SOCIAL_MEDIA_SOURCE = "social"


#: `MediaObject.source` of what the library holds: what Nora made or fetched.
LIBRARY_SOURCES = ("generated", "fetched")


def born_in_room(obj: MediaObject, *, platform: str, conversation_id: str) -> bool:
    """Whether `obj` was born in this room, by its provenance's `platform` and
    `conversation_id`. A row that names no room is born in none."""
    prov = obj.provenance or {}
    return (prov.get("platform"), prov.get("conversation_id")) == (platform, conversation_id)


def handle_hex(raw: str) -> str:
    """Extract the hex handle without adjoining label letters. Reject fragments shorter than the
    rendered width.
    """
    token = raw.strip().strip("[]").split()
    tail = token[-1] if token else ""
    return "".join(c for c in tail.lower() if c in "0123456789abcdef")


async def resolve_room_media(
    store: MediaObjectStore, *, code: str, platform: str, conversation_id: str,
) -> MediaLookup:
    """Resolve within this room and refuse ambiguous codes. Return available=False for an
    unreadable index so callers cannot report a missing picture.
    """
    from nora.domain.ports import MediaLookup

    hex_code = handle_hex(code)
    if len(hex_code) < HANDLE_CHARS:
        return MediaLookup(available=True, objects={})
    return await store.lookup_prefix(
        handle=hex_code, rooms=(room_key(platform, conversation_id),))


async def fetched_here(
    store: MediaObjectStore, *, code: str, platform: str, conversation_id: str,
) -> MediaLookup:
    """What `media_fetch` kept from a link opened in this room, by `resolve_room_media`'s rules. No
    message carries it, so `room_sightings` cannot find it."""
    from nora.domain.ports import MediaLookup

    found = await resolve_room_media(
        store, code=code, platform=platform, conversation_id=conversation_id)
    return MediaLookup(available=found.available, reason=found.reason, objects={
        sha: o for sha, o in found.objects.items() if o.source == "fetched"})


#: Share the lookup window with document images so the same handle resolves consistently.
ROOM_MEDIA_DAYS = 90
ROOM_MEDIA_ROWS = 1000
_MS_PER_DAY = 86_400_000


@dataclass(frozen=True)
class Sighting:
    """Message rows establish room custody because the content index can span rooms. Omit sender
    identity.
    """

    sha256: str
    media_type: str
    filename: str
    sent_ms: int
    cover: bool
    cover_body: str = ""

    @property
    def handle(self) -> str:
        return self.sha256[:HANDLE_CHARS]


@dataclass(frozen=True)
class RoomSightings:
    """A capped search cannot establish absence beyond its window."""

    sightings: list[Sighting]
    truncated: bool = False
    revoked: frozenset[str] = frozenset()


async def room_sightings(
    store: RecordStore, *, platform: str, conversation_id: str, now_ms: int,
    window: int = 0, days: int = ROOM_MEDIA_DAYS,
    media: MediaObjectStore | None = None, closed: frozenset[int],
) -> RoomSightings:
    """Read distinct blobs from the caller's room in recency order. Propagate failures so
    callers can distinguish unavailable history from no matches. `closed` lines are left out.
    """
    days = max(1, min(days, ROOM_MEDIA_DAYS))
    # Project at now_ms because a historical lookup must exclude later edits and reactions.
    rows = {
        r.id: r
        for r in (await store.recent(
            conversation_id=conversation_id, limit=window, as_of_ms=now_ms)
            if window > 0 else []) if r.id not in closed
    }
    # Over-fetch by one: a full answer means there may be more behind it.
    fetched = await store.media_rows(
        platform=platform, conversation_id=conversation_id, since_ts=now_ms - days * _MS_PER_DAY,
        limit=ROOM_MEDIA_ROWS + 1, as_of_ms=now_ms,
    )
    truncated = len(fetched) > ROOM_MEDIA_ROWS
    for r in fetched[:ROOM_MEDIA_ROWS]:
        if r.id not in closed:
            rows.setdefault(r.id, r)
    seen: dict[str, Sighting] = {}
    for row in sorted(rows.values(), key=lambda r: (r.ts, r.id), reverse=True):
        for blob in blobs_from_media_json(row.media_json):
            is_cover = blob.role == COVER_ROLE
            old = seen.get(blob.sha256)
            if old is None:
                seen[blob.sha256] = Sighting(
                    blob.sha256, blob.media_type, blob.filename or "", row.ts,
                    is_cover, (row.body or "") if is_cover else "",
                )
            elif old.cover and not is_cover:
                seen[blob.sha256] = replace(old, cover=False, cover_body="")
            elif old.cover and is_cover and not old.cover_body:
                seen[blob.sha256] = replace(old, cover_body=row.body or "")
    if media is None or not seen:
        return RoomSightings(list(seen.values()), truncated)
    decision = await media.lookup(sha256s=tuple(seen))
    if not decision.available:
        raise ValueError("media visibility is unavailable")
    return RoomSightings([item for sha, item in seen.items() if sha not in decision.revoked],
                         truncated, decision.revoked)


def code_matches(sightings: Iterable[Sighting], code: str) -> dict[str, Sighting]:
    """Return all hash-prefix matches because distinct blobs can share a short code."""
    return {s.sha256: s for s in sightings if s.sha256.startswith(code)}


def room_photos(sightings: Iterable[Sighting]) -> list[Sighting]:
    """Exclude covers and nonvisual attachments. Include stickers because stored metadata cannot
    reliably separate them from photos.
    """
    return [
        s for s in sightings
        if not s.cover and parse_media_type(s.media_type)[0] in ("image", "video")
    ]


def reading_matches(obj: MediaObject, query: str) -> bool:
    """Match all words against readable content only because provenance can reveal room names.
    An empty query matches all.
    """
    words = [w.casefold() for w in query.split() if w]
    hay = (obj.title.casefold(), obj.description.casefold(), obj.content.casefold())
    return all(any(w in h for h in hay) for w in words)


def label_from_media_type(media_type: str) -> str:
    """Infer only what the stored type proves. MIME alone cannot establish a voice note or cover.
    Never read a label from the body: a typed voice-note label would render unclipped."""
    top, subtype = parse_media_type(media_type)
    if not top:
        return "file"
    if top == "audio":
        return "audio"
    if top == "application":
        return "document" if subtype in _DOCUMENT_SUBTYPES else "file"
    return _BY_TOP_LEVEL.get(top, "file")


def label_agrees(label: str, media_type: str) -> bool:
    """Allow compatible refinements such as voice notes and covers because MIME lacks those
    distinctions.
    """
    if not label or label not in LABELS:
        return False
    derived = label_from_media_type(media_type)
    if label == derived:
        return True
    if label == "voice note":
        return derived == "audio"
    if label in ("sticker", "cover image"):
        return derived == "image"
    return False


def label_for(ref: MediaRef) -> str:
    """Always supply a human label so attachment-only messages remain visible without exposing
    filenames or ids.
    """
    if ref.sticker:
        return "sticker"
    media_type = resolve_media_type(declared=ref.media_type, filename=ref.filename)
    top, subtype = parse_media_type(media_type)
    if not top:
        return "file"
    if top == "audio":
        return "voice note" if ref.voice_note else "audio"
    if top == "application":
        return "document" if subtype in _DOCUMENT_SUBTYPES else "file"
    label = _BY_TOP_LEVEL.get(top, "file")
    # A shared item's still picture says so, because it is not the item: see
    # `LABELS`. Only for an image, since that is the one shape a preview has
    # ever arrived as; anything else keeps its plain label.
    if ref.on_demand and label == "image":
        return "cover image"
    return label


# Strip brackets and controls because descriptions could otherwise escape or forge placeholders.
_FORBIDDEN = str.maketrans({
    "]": None,
    "[": None,
    **{chr(c): None for c in [*range(0x20), 0x7F] if chr(c) not in "\t\n\r\v\f"},
})


def sanitize_description(raw: str, *, max_chars: int = 0) -> str:
    """Sanitize the rendered sentence only because truncating storage would discard details
    available through media_fetch. Identifiers are screened by the caller at every render,
    because a screen applied at store time can be bypassed by a cache hit.
    """
    collapsed = " ".join(str(raw).split())
    cleaned = collapsed.translate(_FORBIDDEN).strip()
    return cleaned[:max_chars] if max_chars > 0 else cleaned


# Preserve spoken words because a voice note is part of the conversation and a summary changes
# it.
CONTENT_LABELS = frozenset({"voice note"})


def media_detail(
    *, label: str, title: str, description: str, content: str = "",
) -> str:
    """Join nonempty title and description without dangling separators. Content is a voice
    note's detail and the fallback for any label. Empty output leaves the placeholder bare.
    """
    if label in CONTENT_LABELS and content:
        return content
    headline = " - ".join(part for part in (title, description) if part)
    return headline or content


# Match longer labels first so shorter alternatives cannot consume their prefixes.
_PLACEHOLDER_RE = re.compile(
    r"\[(" + "|".join(re.escape(x) for x in sorted(LABELS, key=len, reverse=True))
    + r") ([0-9a-f]{" + str(HANDLE_CHARS) + r"})\]"
)
_PADDED_PLACEHOLDER_RE = re.compile(_PLACEHOLDER_RE.pattern + r" ?")


def placeholders_in(body: str) -> tuple[tuple[str, str], ...]:
    """Preserve recorded labels and order because the label determines whether a reading
    represents speech or a summary.
    """
    return tuple(
        (m.group(1), m.group(2)) for m in _PLACEHOLDER_RE.finditer(body)
    )


def enrich_placeholders(body: str, details: Mapping[str, str]) -> str:
    """Render custody markers using details from the row's own blobs."""
    if not details:
        return body

    def _sub(match: re.Match[str]) -> str:
        label, handle = match.group(1), match.group(2)
        detail = details.get(handle, "")
        return render_placeholder(label, handle, detail)

    return _PLACEHOLDER_RE.sub(_sub, body)


def without_media_markers(body: str | None, revoked_digests: Iterable[str]) -> str | None:
    if body is None:
        return None
    handles = frozenset(digest[:HANDLE_CHARS] for digest in revoked_digests)
    if not handles:
        return body
    stripped = _PADDED_PLACEHOLDER_RE.sub(
        lambda match: "" if match[2] in handles else match[0], body,
    )
    return stripped.rstrip() if stripped != body else body


def render_placeholder(label: str, handle: str = "", description: str = "") -> str:
    """Require custody before showing a handle and a handle before showing a reading so
    placeholders cannot imply access to missing bytes.
    """
    if not handle:
        return f"[{label}]"
    if not description:
        return f"[{label} {handle}]"
    return f"[{label} {handle}: {description}]"


def placeholder_suffix(
    labels: tuple[str, ...],
    handles: tuple[str, ...] = (),
) -> str:
    """Reproduce the exact space-separated attachment suffix so handle insertion leaves authored
    text untouched.
    """
    padded_handles = handles + ("",) * (len(labels) - len(handles))
    return " ".join(
        render_placeholder(a, b)
        for a, b in zip(labels, padded_handles, strict=True)
    )


#: What a sender's text may hold and Postgres cannot read back as JSON.
_NOT_STORABLE = re.compile("[\x00\ud800-\udfff]")


def media_json(blobs: tuple[MediaBlob, ...]) -> str | None:
    """Encode held attachments consistently across stores. None means no bytes were retained.
    A sender's name and type lose what the database could not read as JSON."""
    return json.dumps([_media_entry(blob) for blob in blobs]) if blobs else None


def _media_entry(blob: MediaBlob) -> dict[str, object]:
    return {
        "sha256": blob.sha256,
        "media_type": _NOT_STORABLE.sub("", blob.media_type),
        "size": blob.size,
        "filename": blob.filename and _NOT_STORABLE.sub("", blob.filename),
        **({"role": blob.role} if blob.role else {}),
        **({"width": blob.width, "height": blob.height}
           if blob.width and blob.height else {}),
    }


def blobs_from_media_json(text: str | None) -> tuple[MediaBlob, ...]:
    """`media_json`'s inverse, total: NULL or anything malformed is `()`."""
    if not text:
        return ()
    try:
        items = json.loads(text)
    except (TypeError, ValueError):
        return ()
    if not isinstance(items, list):
        return ()
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("sha256"), str):
            return ()
        out.append(MediaBlob(
            sha256=item["sha256"], media_type=str(item.get("media_type") or ""),
            size=int(item.get("size") or 0), filename=item.get("filename"),
            role=str(item.get("role") or ""),
            width=item.get("width"), height=item.get("height"),
        ))
    return tuple(out)


TranscriptKind = Literal["all", "text", "media", "image", "video", "audio"]
TRANSCRIPT_MARKER_PATTERN = (
    r"\[(" + "|".join(sorted(LABELS)) + r")( [0-9a-f]{6})?\]"
)


def transcript_matches_kind(
    body: str | None, attachments: str | None, kind: TranscriptKind,
) -> bool:
    if kind == "all":
        return True
    if kind == "text":
        return bool(re.sub(TRANSCRIPT_MARKER_PATTERN, "", body or "").strip())
    blobs = blobs_from_media_json(attachments)
    if kind == "media":
        return bool(blobs)
    return any(parse_media_type(blob.media_type)[0] == kind for blob in blobs)


def body_with_handles(
    body: str,
    labels: tuple[str, ...],
    handles: tuple[str, ...],
) -> str:
    """Add handles to the stored suffix only. Keep descriptions out because transcript readers
    consume the body verbatim.
    """
    if not labels:
        return body
    old = placeholder_suffix(labels)
    if not body.endswith(old):
        return body
    return body[: len(body) - len(old)] + placeholder_suffix(labels, handles)


_ANY_PLACEHOLDER = (
    r"\[(?:" + "|".join(re.escape(x) for x in sorted(LABELS, key=len, reverse=True))
    + r")(?: ([0-9a-f]{" + str(HANDLE_CHARS) + r"}))?\]")


def handles_at_the_end(body: str, count: int) -> tuple[str, ...] | None:
    """What `body_with_handles` wrote for each of `count` attachments, in their order, empty for one
    that was not stored. None where the body does not end with as many."""
    found = re.search(r"(?:^|\s)" + " ".join([_ANY_PLACEHOLDER] * count) + r"\Z", body)
    return None if found is None else tuple(handle or "" for handle in found.groups())


@dataclass(frozen=True)
class VideoReadingKey:
    """Key video readings by content, provider and model because a gateway may drop video while
    returning success. Include chunk limits for coverage and the reading digest for prompt and
    encoding changes.
    """

    sha256: str
    provider: str
    model: str
    chunk_seconds: int
    chunk_max: int
    reading_digest: str


#: Separate automatic reads from model requests so metrics reflect who initiated the fetch.
MEDIA_FETCH_CALLERS: tuple[str, ...] = ("model", "social_fetch", "summons")
