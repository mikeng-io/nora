"""Media labels describe registered media types, with custody keyed by hash."""

from __future__ import annotations

import json
import mimetypes
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

    from nora.domain.ports import MediaLookup, MediaObjectStore, RecordStore

# How much of the sha256 rides in the rendered placeholder. Six hex characters is a
# handle, not an identity: it is what makes `[image a3f2c1]` legible in a transcript and
# quotable back to Nora, while the row keeps the whole digest.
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

# The label a top-level type earns on its own. Everything not here is `file`:
# `font/`, `model/`, `multipart/`, `message/` and unrecognised `application/`
# subtypes are all "something arrived and it is not a thing you could look at
# or listen to", and inventing five labels for five things Nora can do nothing
# differently about would be taxonomy for its own sake.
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

# Every label this module can produce. A closed set is what makes a rendered
# placeholder's LABEL and HANDLE safe by construction: those two can only ever be one of
# these plus hex, so no sender-supplied string reaches the body through them.
LABELS = frozenset({
    "image", "cover image", "video", "audio", "voice note", "document", "file",
    "sticker",
})

#: `MediaBlob.role` for the still picture a shared item arrived with. The only
#: role there is; an absent role is an ordinary attachment somebody sent.
COVER_ROLE = "cover"


@dataclass(frozen=True)
class MediaRef:
    """One attachment as the PLATFORM described it. Never a custody claim."""

    platform_id: str
    media_type: str = ""
    filename: str | None = None
    size: int | None = None
    voice_note: bool = False
    # A SEPARATE axis from the media type, exactly like `voice_note` above and
    # for the identical reason: a sticker IS an image, so `image/webp` cannot
    # tell pack art from somebody's photograph — and Signal declares no type
    # for a sticker at all. The flag is what finally makes the `"sticker"`
    # member of LABELS something produced rather than merely declared.
    sticker: bool = False
    # The platform's OWN handle for something `platform_id` cannot name — a
    # Signal `(packId, stickerId)` pair, a Discord sticker id and format.
    # Opaque: the domain transports and stores it and never parses it. It is
    # never rendered, never logged above debug, and never placed in model
    # context. Only the adapter that wrote it reads it.
    fetch_token: str = ""
    # READ ONLY WHEN ASKED. Custody is unchanged: the bytes are still copied
    # and the handle is still rendered. What this turns off is the ingest
    # comprehension pass (`nora/ingest/stages/media.py` schedules no subject
    # for it), so no model looks at the bytes until `media_fetch` is called on
    # the handle. Set by an adapter for an attachment that is a PREVIEW of
    # something posted elsewhere rather than something a member sent: an
    # Instagram reel, post or story shared into a room arrives with its
    # thumbnail. Nora reads shared content only when tagged, never on every
    # share. A property of the ref,
    # never of the bytes: the same bytes later sent as a direct photo are
    # read then, because the comprehension job keys on whether the ROW has
    # been read, not on whether the bytes were ever seen.
    on_demand: bool = False


@dataclass(frozen=True)
class MediaBlob:
    """One attachment Nora actually HOLDS, keyed by the hash of its bytes."""

    sha256: str
    media_type: str
    size: int
    filename: str | None = None
    # WHAT THESE BYTES WERE TO THE MESSAGE, not what they are. `""` is an
    # attachment somebody sent; `COVER_ROLE` is the still picture a shared
    # reel, post or story arrived with (`MediaRef.on_demand`, set by the
    # adapter). It rides here because `MediaRef` is gone by the time anything
    # asks: `media_json` holds blobs, and `media_fetch` has only that row to
    # tell a cover from a photo when it serves the handle. A property of this
    # SIGHTING, never of the bytes: the same bytes sent later as a photo are
    # a second blob entry with no role.
    role: str = ""

    @property
    def handle(self) -> str:
        return self.sha256[:HANDLE_CHARS]


@dataclass(frozen=True)
class MediaObject:
    """One row of Nora's unified media index (DEC-138)."""

    sha256: str
    media_type: str
    size: int
    source: str
    description: str
    provenance: dict[str, object] | None = None
    describe_model: str | None = None
    created_at_ms: int = 0
    # Defaulted, so a construction site that has read nothing (the ingest
    # index write, `generate_image`) yields the honest "not comprehended yet"
    # row.
    title: str = ""
    content: str = ""

    @property
    def handle(self) -> str:
        return self.sha256[:HANDLE_CHARS]

    @property
    def caveat(self) -> str:
        """The sentence this READ has to carry about what it did NOT see."""
        return str((self.provenance or {}).get("media_caveat", ""))

    @property
    def comprehended(self) -> bool:
        """Whether anything has actually read these bytes."""
        return bool(self.title or self.description or self.content)

    # Generated-media provenance accessors (NULL-equivalent when the object
    # is not generated): the generated-image library shape (DEC-137).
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


@dataclass(frozen=True)
class MediaBytes:
    """The result of asking a platform for one attachment's bytes."""

    available: bool
    data: bytes = b""
    reason: str = ""


def parse_media_type(raw: str) -> tuple[str, str]:
    """`(top_level, subtype)` per RFC 6838, or `("", "")` if it is not one."""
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
    """The media type to record: what the platform declared, else what the stdlib's registry
    infers from the filename, else `""`.
    """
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
    """The container type read off the leading bytes, or `""` if none of the known signatures
    match.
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
        # ISO base media format (ISO/IEC 14496-12): the `ftyp` box names the
        # brand, and the brand is the only thing separating an .m4a from an
        # .mp4 — the container is identical. `M4A`/`M4B` are the registered
        # audio brands; everything else here (`isom`, `mp42`, `avc1`, `qt  `)
        # is a video container. That distinction is from the brand registry,
        # NOT measured on this deployment, which is exactly why
        # `ground_media_type` refuses a sniff that disagrees with the
        # top-level type the platform declared.
        return "audio/mp4" if data[8:11] in (b"M4A", b"M4B") else "video/mp4"
    return ""


def ground_media_type(*, declared: str, data: bytes) -> str:
    """A declared WILDCARD subtype replaced by what the BYTES say it is."""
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


def born_in_room(obj: MediaObject, *, platform: str, conversation_id: str) -> bool:
    """Whether `obj` was born in this room, by its provenance's `platform` and
    `conversation_id`. A row that names no room is born in none."""
    prov = obj.provenance or {}
    return (prov.get("platform"), prov.get("conversation_id")) == (platform, conversation_id)


def handle_hex(raw: str) -> str:
    """The hex handle inside whatever was passed: `a3f2c1`, `[image a3f2c1]`, `image a3f2c1`
    or a full sha256 all reduce to the same lowercase hex run.
    """
    token = raw.strip().strip("[]").split()
    tail = token[-1] if token else ""
    return "".join(c for c in tail.lower() if c in "0123456789abcdef")


async def resolve_room_media(
    store: MediaObjectStore, *, code: str, platform: str, conversation_id: str,
) -> MediaLookup:
    """The media objects whose code is `code` and which were born in this room.
    `available=False` when the index could not be read: «I couldn't check», never «no such
    picture».
    """
    from nora.domain.ports import MediaLookup

    hex_code = handle_hex(code)
    if len(hex_code) < HANDLE_CHARS:
        return MediaLookup(available=True, objects={})
    found = await store.lookup_prefix(handle=hex_code)
    if not found.available:
        return found
    return MediaLookup(available=True, objects={
        sha: o for sha, o in found.objects.items()
        if born_in_room(o, platform=platform, conversation_id=conversation_id)
    })


#: How far back a room's media can be resolved or searched, and how many media-bearing
#: message rows one read takes. ONE pair of numbers for `media_fetch`,
#: `computer_import`, `media_search`'s room scope and the documents' Image resolver, so
#: the windows cannot drift apart. 1000 rows leaves wide headroom over a busy room's 90
#: days, and a row is a few hundred bytes.
ROOM_MEDIA_DAYS = 90
ROOM_MEDIA_ROWS = 1000
_MS_PER_DAY = 86_400_000


@dataclass(frozen=True)
class Sighting:
    """One content address as THIS room's own message rows record it: its recorded type and
    filename, when it was last sent, and whether EVERY sighting of it was a shared item's
    cover (`MediaBlob.role`; the same bytes sent as a photo too make it somebody's
    picture). `cover_body` is the body of the newest row that held it as a cover, for the
    link that row carries.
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
    """`room_sightings`' answer. `truncated` says the row cap cut the read short: media older
    than the newest `ROOM_MEDIA_ROWS` rows was NOT looked at, so a code that is not found
    is «could not check that far», never «no such picture».
    """

    sightings: list[Sighting]
    truncated: bool = False
    revoked: frozenset[str] = frozenset()


async def room_sightings(
    store: RecordStore, *, conversation_id: str, now_ms: int,
    window: int = 0, days: int = ROOM_MEDIA_DAYS,
    media: MediaObjectStore | None = None,
) -> RoomSightings:
    """Every distinct blob this ONE room's message rows hold, newest sighting first: the
    `window` newest rows (`recent`, which includes her own sent rows; 0 skips it) plus
    every human row with media in the last `days` (`media_rows`, which reaches past any
    window). The conversation is the caller's own, never a model argument.
    """
    days = max(1, min(days, ROOM_MEDIA_DAYS))
    # `now_ms` is also the projection bound: a caller whose instant is
    # earlier (a session replaying an evidence time) sees no row posted after
    # it and no edit/reaction recorded after it — the resolver answers as of
    # its own instant, never as of the live one.
    rows = {
        r.id: r
        for r in (await store.recent(
            conversation_id=conversation_id, limit=window, as_of_ms=now_ms)
            if window > 0 else [])
    }
    # Over-fetch by one: a full answer means there may be more behind it.
    fetched = await store.media_rows(
        conversation_id=conversation_id, since_ts=now_ms - days * _MS_PER_DAY,
        limit=ROOM_MEDIA_ROWS + 1, as_of_ms=now_ms,
    )
    truncated = len(fetched) > ROOM_MEDIA_ROWS
    for r in fetched[:ROOM_MEDIA_ROWS]:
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
    """The sightings whose sha256 starts with `code` (already reduced to hex by
    `handle_hex`), keyed by the full sha256: one blob seen in several rows is one match,
    and two blobs sharing a 6-hex prefix are two. More than one is AMBIGUOUS, for the
    caller to refuse with the candidates, never to pick.
    """
    return {s.sha256: s for s in sightings if s.sha256.startswith(code)}


def room_photos(sightings: Iterable[Sighting]) -> list[Sighting]:
    """The sightings people SENT as pictures or clips: a shared item's cover is a preview of
    something posted elsewhere, and voice notes and documents are not photos. Stickers are
    not separable from photos in `media_json` and stay in.
    """
    return [
        s for s in sightings
        if not s.cover and parse_media_type(s.media_type)[0] in ("image", "video")
    ]


def reading_matches(obj: MediaObject, query: str) -> bool:
    """Whether every word of `query` is a case-insensitive substring of the object's title,
    description or content: the comprehension fields, the same three
    `SqlMediaObjectStore.search` reads, and NOT its provenance text (an inbound row's
    provenance names a room, which a query must not match on). An empty query matches
    everything.
    """
    words = [w.casefold() for w in query.split() if w]
    hay = (obj.title.casefold(), obj.description.casefold(), obj.content.casefold())
    return all(any(w in h for h in hay) for w in words)


def label_from_media_type(media_type: str) -> str:
    """The label a RECORDED media type earns on its own."""
    top, subtype = parse_media_type(media_type)
    if not top:
        return "file"
    if top == "audio":
        return "audio"
    if top == "application":
        return "document" if subtype in _DOCUMENT_SUBTYPES else "file"
    return _BY_TOP_LEVEL.get(top, "file")


def label_agrees(label: str, media_type: str) -> bool:
    """Whether a label CLAIMED by a body is consistent with the recorded type."""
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
    """What KIND of thing this is, in words the group would use."""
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


# Characters a description may never contain, and why each one: `]` would close the
# placeholder early, leaving the rest reading as body prose the room never wrote; `[`
# would open a second one, so a description could forge a placeholder; the C0 control
# range and DEL would forge a transcript LINE (newline/CR) or worse, an escape sequence
# (ESC) read by whatever terminal or log later renders the transcript — a surface that
# never expected model output to control it. `\t \n \r \v \f` are exempted from this
# table because the whitespace collapse below already turns each of them into a single
# space; deleting them here first would just make that step redundant.
_FORBIDDEN = str.maketrans({
    "]": None,
    "[": None,
    **{chr(c): None for c in [*range(0x20), 0x7F] if chr(c) not in "\t\n\r\v\f"},
})


def sanitize_description(raw: str, *, max_chars: int = 0) -> str:
    """A model's sentence, made safe to render inside a placeholder."""
    collapsed = " ".join(str(raw).split())
    cleaned = collapsed.translate(_FORBIDDEN).strip()
    return cleaned[:max_chars] if max_chars > 0 else cleaned


# The label whose comprehension is the WORDS IN THE ROOM rather than a description OF
# something. A voice note is conversation content (`nora/ingest/stages/media.py`), and
# collapsing it to «title - description» would have Nora read a summary of what people
# said instead of hearing it.
CONTENT_LABELS = frozenset({"voice note"})


def media_detail(
    *, label: str, title: str, description: str, content: str = "",
) -> str:
    """What rides after the colon in `[image a3f2c1: …]` at RENDER time."""
    if label in CONTENT_LABELS and content:
        return content
    headline = " - ".join(part for part in (title, description) if part)
    return headline or content


# `[<label> <handle>]` for any label this module can produce, with the handle
# captured. A CLOSED alternation over `LABELS` plus fixed-width hex, built from
# the frozenset rather than hand-written, so a new label cannot be added to the
# taxonomy and silently miss the transcript join. Longest-first, or `audio`
# would win the prefix of nothing and `voice note` would never match.
_PLACEHOLDER_RE = re.compile(
    r"\[(" + "|".join(re.escape(x) for x in sorted(LABELS, key=len, reverse=True))
    + r") ([0-9a-f]{" + str(HANDLE_CHARS) + r"})\]"
)
_PADDED_PLACEHOLDER_RE = re.compile(_PLACEHOLDER_RE.pattern + r" ?")


def placeholders_in(body: str) -> tuple[tuple[str, str], ...]:
    """`(label, handle)` for every placeholder in a stored body, in order."""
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
    """`[image]` before custody, `[image a3f2c1]` after it, and `[image a3f2c1: a plate of
    noodles - …]` once something has read the bytes.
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
    """The trailing run of placeholders for one message's attachments."""
    padded_handles = handles + ("",) * (len(labels) - len(handles))
    return " ".join(
        render_placeholder(a, b)
        for a, b in zip(labels, padded_handles, strict=True)
    )


def media_json(blobs: tuple[MediaBlob, ...]) -> str | None:
    """The `messages.media_json` text for one message, or None when Nora holds nothing for
    it.
    """
    if not blobs:
        return None
    return json.dumps([
        {
            "sha256": blob.sha256,
            "media_type": blob.media_type,
            "size": blob.size,
            "filename": blob.filename,
            **({"role": blob.role} if blob.role else {}),
        }
        for blob in blobs
    ])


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
    """Re-render `body`'s attachment placeholders with the handles now held."""
    if not labels:
        return body
    old = placeholder_suffix(labels)
    if not body.endswith(old):
        return body
    return body[: len(body) - len(old)] + placeholder_suffix(labels, handles)


@dataclass(frozen=True)
class VideoReadingKey:
    """Everything a question-less video reading is a function of."""

    sha256: str
    provider: str
    model: str
    chunk_seconds: int
    chunk_max: int
    reading_digest: str


#: Who asked for a `media_fetch` read: the MODEL, calling the tool itself,
#: `instagram_read`, reading each item of a post or story on its own, or the public
#: `summons`, reading the tagged post's items before its turn (`nora.app.summons`). The
#: `caller` label on `nora_media_fetch_total`, so automatic readings never read as Nora
#: looking; derived here once, read by the code that increments and by the help text.
MEDIA_FETCH_CALLERS: tuple[str, ...] = ("model", "instagram_read", "summons")
# Retained citation: DEC-138
# Retained citation: DEC-137
