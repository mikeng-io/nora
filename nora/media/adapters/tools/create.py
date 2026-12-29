from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal, get_args, get_type_hints

from nora.agent.egress import scan_identifiers, scan_outside
from nora.agent.toolkit.files import (
    _COVER_NOTE,
    _MEDIA_READING_NOTE,
    _handle_hex,
    _is_external_reference,
)
from nora.agent.toolkit.results import (
    HELD,
    _record_media,
    _send_status,
    held_note,
    unsent_note,
)
from nora.domain.media import (
    HANDLE_CHARS,
    MediaBlob,
    MediaObject,
    blobs_from_media_json,
    code_matches,
    fetched_here,
    parse_media_type,
    room_sightings,
)
from nora.domain.ports import (
    ImageReference,
    ImageSize,
    OutboundAttachment,
)
from nora.memory import remember_tool_words

log = logging.getLogger("nora.tools")


class _UnreadableReferenceError(Exception):
    """A read failed, so whether the reference is held is not known."""


class _IncompleteReferenceReadError(Exception):
    pass


def _make__serve_media(deps):
    content_checks = deps.content_checks
    metrics = deps.metrics

    def _serve_media(
        sha256: str,
        description: str,
        *,
        cached: bool,
        code: str | None = None,
        cover: bool = False,
        kept: str | None = None,
    ) -> dict:
        """The `ok` path, with the untrusted-egress screen run on EVERY serve."""
        if scan_identifiers(description, content_checks=content_checks) is not None:
            # An identifier the model transcribed off the image — dropped with a
            # note, the shape `about` uses for a conclusion that carries one. The
            # status stays `ok` (she DID look), but the words never leave.
            _record_media(metrics, "ok", cached=cached, withheld=True)
            withheld = (
                "I looked, and it has what looks like a phone number or an "
                "ID in it, so I won't repeat what it said. Describe it only "
                "in general terms, without the contact details."
            )
            return {
                "status": "ok",
                "code": code,
                "withheld": True,
                "note": f"{withheld} {_COVER_NOTE}" if cover else withheld,
            }
        _record_media(metrics, "ok", cached=cached, chars=len(description))
        remember_tool_words(description)
        # Vision descriptions are private impressions of someone else's media. Frame them as such to
        # prevent quoting them back as facts.
        served: dict[str, object] = {
            "status": "ok",
            "code": code,
            "description": description,
            "note": _MEDIA_READING_NOTE,
        }
        if cover:
            served["note"] = f"{served['note']} {_COVER_NOTE}"
        if kept:
            served["note"] = f"{served['note']} {kept}"
        return served

    return _serve_media


def _make__canonical_self(deps):
    media_store = deps.media_store

    async def _canonical_self(marker: str, tool: str) -> str | None:
        """Limit the custody exemption to the canonical self image hash."""
        if len(marker) != 64 or media_store is None:
            return None
        try:
            row = await media_store.get(sha256=marker)
        except Exception:
            log.exception("%s could not read the media index", tool)
            raise _UnreadableReferenceError from None
        if row is None or row.sha256 != marker:
            return None
        role = (row.provenance or {}).get("role")
        if not isinstance(role, str) or role != "self":
            return None
        return marker

    return _canonical_self


def _make__held_image(deps):
    _held_media = _make__held_media(deps)

    async def _held_image(marker: str, tool: str) -> tuple[str, bytes, bool] | None:
        """Check conversation custody first."""
        held = await _held_media(marker, tool)
        return None if held is None else held[:3]

    return _held_image


def _make__held_media(deps):
    blob_store = deps.blob_store
    conversation_id = deps.conversation_id
    store = deps.store
    _canonical_self = _make__canonical_self(deps)
    # Match media_fetch's prefill and transcript_read window so visible picture markers resolve and
    # older ones miss.
    _media_window = deps._media_window
    now_ms = deps._now_ms

    async def _held_media(marker: str, tool: str) -> tuple[str, bytes, bool, str] | None:
        """Check custody while retaining the blob's media type."""
        truncated = from_web = False
        try:
            closed = await deps.closed_lines()
            if tool == "image_create":
                reach = await room_sightings(
                    store, platform=deps.room.platform, conversation_id=conversation_id,
                    now_ms=now_ms(), window=_media_window, closed=closed,
                )
                truncated = reach.truncated
                matches = {sha: sighting.media_type
                           for sha, sighting in code_matches(reach.sightings, marker).items()}
            else:
                rows = await store.recent(conversation_id=conversation_id, limit=_media_window)
                matches = {
                    blob.sha256: blob.media_type
                    for row in rows if row.id not in closed
                    for blob in blobs_from_media_json(row.media_json)
                    if blob.sha256.startswith(marker)
                }
            if matches and deps.media_store is not None:
                lookup = await deps.media_store.lookup(sha256s=tuple(matches))
                if not lookup.available:
                    raise _UnreadableReferenceError
                matches = {sha: kind for sha, kind in matches.items() if sha not in lookup.revoked}
            elif tool == "image_create" and deps.media_store is not None:
                kept = await fetched_here(
                    deps.media_store, code=marker, platform=deps.room.platform,
                    conversation_id=conversation_id)
                if not kept.available:
                    raise _UnreadableReferenceError
                matches = {sha: obj.media_type for sha, obj in kept.objects.items()
                           if parse_media_type(obj.media_type)[0] == "image"}
                from_web = bool(matches)
        except Exception:
            log.exception("%s could not read the transcript", tool)
            raise _UnreadableReferenceError from None
        if len(matches) > 1:
            # Ambiguous — "not a resolvable reference for this edit"
            # (never pick the first, and never fall through to the
            # canonical row below).
            return None
        from_room = bool(matches) and not from_web
        if matches:
            sha256, media_type = next(iter(matches.items()))
        else:
            canonical = await _canonical_self(marker, tool)
            if canonical is None:
                if truncated:
                    raise _IncompleteReferenceReadError
                return None
            sha256, media_type = canonical, "image/*"
        if blob_store is None:
            raise _UnreadableReferenceError
        try:
            data = await blob_store.get(key=sha256)
        except Exception:
            log.exception("%s could not open blob %s", tool, sha256[:HANDLE_CHARS])
            raise _UnreadableReferenceError from None
        if data is None:
            return None
        return sha256, data, from_room, media_type

    return _held_media


def _make_image_create(deps):
    async def image_create(
        prompt: str,
        reference_images: list[str] | None = None,
        size: Literal["small", "medium", "large"] | None = None,
        aspect: Literal["1:1", "16:9", "9:16", "3:2", "2:3"] | None = None,
        quality: Literal["standard", "quality"] | None = None,
        gif_frames: int | None = None,
    ) -> dict:
        """Make an image from a prompt, optionally from photos in this
        conversation, and post it to this chat. Call this when somebody asks
        you to make, draw or edit a picture.

        MUST: load the image-generation skill before calling this tool. It
        holds the canonical reference and the appearance rules, which this
        tool does not repeat.

        `reference_images` takes the marker codes of photos (`a3f2c1` from
        `[image a3f2c1]`){reference_limit}. Each was sent here, or is
        a web picture media_fetch opened and kept here; your own canonical
        picture works in any room. With references and no `aspect`, the first one sets the
        picture's shape. With neither `size` nor `aspect` the shape is the
        provider's choice; set one and the other defaults to medium or 1:1.

        MUST: the prompt goes to an outside service, so it never carries a
        name, phone number, address or other identifier.

        `status` is one of:
        - `ok`: made, and posted here unless the result carries a `url`.
        - `held_for_review`: made and held before delivery.
        - `nothing_found`: the prompt was refused, or a reference is not a photo held here.
        - `unavailable`: it cannot be made or sent right now.
        Every result carries a `note` saying how to report it.

        Args:
            prompt: What the picture shows, written for the image model.
            reference_images: Optional marker codes of photos, or your canonical picture.
            size: Optional size tier.
            aspect: Optional aspect ratio.
            quality: Optional model tier; "quality" is the costlier one.
            gif_frames: Optional; makes a looping GIF with this many frames (2 to 16).
        """
        c = SimpleNamespace(
            prompt=prompt,
            content_checks=deps.content_checks,
            reference_images=reference_images,
            size=size,
            aspect=aspect,
            quality=quality,
            gif_frames=gif_frames,
            blob_store=deps.blob_store,
            conversation_id=deps.conversation_id,
            deliverer=deps.deliverer,
            image_generator=deps.image_generator,
            image_refs_allowed=deps.image_refs_allowed,
            media_store=deps.media_store,
            room=deps.room,
            _held_image=_make__held_image(deps),
        )
        k_, _, v_ = await _image_create__prepare(c)
        if k_:
            return v_
        k_, _, v_ = await _image_create__gif(c)
        if k_:
            return v_
        k_, _, v_ = await _image_create__generate(c)
        if k_:
            return v_
        if c.result.status == "ok":
            k_, _, v_ = await _image_create__log(c)
            if k_:
                return v_
            if c.result.raw:
                k_, _, v_ = await _image_create__store_blob(c)
                if k_:
                    return v_
                k_, _, v_ = await _image_create__out(c)
                if k_:
                    return v_
            k_, _, v_ = await _image_create__artifact(c)
            if k_:
                return v_
        k_, _, v_ = await _image_create__empty(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return image_create


async def _image_create__prepare(c):
    if c.image_generator is None:
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I can't make images right now. Say "
                    "so, but do not invent one and do not say there is no such thing."
                ),
            },
        )
    if isinstance(c.reference_images, str):
        c.reference_images = [c.reference_images]
    c.wanted_refs = [r for r in c.reference_images or () if r is not None]
    if c.wanted_refs and (not c.image_refs_allowed):
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I can't use reference photos right "
                    "now: that feature is switched off. I can still make an image from text alone."
                ),
            },
        )
    c.refs: tuple[ImageReference, ...] = ()
    if c.wanted_refs:
        c.markers: list[str] = []
        for _w1 in c.wanted_refs:
            c.code = _w1
            if _is_external_reference(c.code):
                return (
                    True,
                    None,
                    {
                        "status": "nothing_found",
                        "note": (
                            "That is a link, and I take a code. Open it with media_fetch "
                            "first: a picture it keeps gets a code, and that code works here. "
                            "Nothing was made."
                        ),
                    },
                )
            c.marker = _handle_hex(c.code)
            if len(c.marker) < HANDLE_CHARS:
                return (
                    True,
                    None,
                    {
                        "status": "nothing_found",
                        "note": (
                            "I can't find a photo "
                            "with that code here. Say you can't use it rather than guessing."
                        ),
                    },
                )
            c.markers.append(c.marker)
        c.markers = list(dict.fromkeys(c.markers))
        c.max_refs = c.image_generator.max_reference_images
        if len(c.markers) > c.max_refs:
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        f"That is {len(c.markers)} "
                        f"photos, and I can use at most {c.max_refs} in one picture. Nothing was "
                        f"made. "
                        f"Ask which {c.max_refs} to use, or make it from fewer."
                    ),
                },
            )
        c.refs = tuple(ImageReference(marker_code=m) for m in c.markers)
    c.image_size = None
    if c.size is not None or c.aspect is not None:
        c.tier: Literal["small", "medium", "large"] = "medium"
        for _w2 in get_args(get_type_hints(ImageSize)["tier"]):
            c.option_t = _w2
            if c.size == c.option_t:
                c.tier = c.option_t
        c.ratio: Literal["1:1", "16:9", "9:16", "3:2", "2:3"] = "1:1"
        for _w3 in get_args(get_type_hints(ImageSize)["aspect_ratio"]):
            c.option_r = _w3
            if c.aspect == c.option_r:
                c.ratio = c.option_r
        c.image_size = ImageSize(tier=c.tier, aspect_ratio=c.ratio)
    c.quality_kind: Literal["standard", "quality"] | None = None
    if c.quality == "quality":
        c.quality_kind = "quality"
    c.room_photos: list[str] = []

    def _made_note(what: str) -> str:
        if c.room_photos:
            return f"{what} Say in your reply that it was made from photos sent here."
        return what

    c._made_note = _made_note

    return (False, None, None)


async def _image_create__gif(c):
    if c.gif_frames is None:
        return (False, None, None)
    if c.gif_frames < 2:
        note = "A GIF needs 2 to 16 frames. Leave gif_frames out for a still picture."
        return (True, None, {"status": "unavailable", "note": note})
    if not c.image_generator.max_gif_frames:
        note = "I can only make still images right now, not GIFs. Say so, and offer a still."
        return (True, None, {"status": "unavailable", "note": note})
    return (False, None, None)


async def _image_create__generate(c):
    if scan_outside(c.prompt, content_checks=c.content_checks):
        return (True, None, {
            "status": "nothing_found", "note": "Remove private material from the prompt."
        })

    resolved: dict[str, bytes] = {}
    for ref in c.refs:
        marker = ref.marker_code
        try:
            held = await c._held_image(marker, "image_create")
        except _IncompleteReferenceReadError:
            return True, None, {
                "status": "unavailable",
                "note": "The chat has older photos outside the lookup. No image was made.",
            }
        except _UnreadableReferenceError:
            return True, None, {
                "status": "unavailable",
                "note": "I couldn't check that reference photo just now, so I can't say whether "
                        "I have it. No image was made.",
            }
        if held is None:
            return True, None, {
                "status": "nothing_found",
                "note": "I couldn't open that reference photo here. No image was made.",
            }
        sha256, data, from_room = held
        resolved[marker] = data
        if from_room:
            c.room_photos.append(sha256)

    async def resolve(marker: str) -> bytes | None:
        return resolved.get(marker)

    try:
        c.result = await c.image_generator.generate(
            prompt=c.prompt,
            reference_images=c.refs if c.refs else None,
            size=c.image_size,
            quality=c.quality_kind,
            reference_resolver=resolve if c.refs else None,
            gif_frames=c.gif_frames,
        )
    except Exception:
        log.exception("image_create raised")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I couldn't make that image just "
                    "now. Say so, and do not describe an image that wasn't made."
                ),
            },
        )
    return (False, None, None)


async def _image_create__log(c):
    log.info("image_gen: generated via %s", c.result.provider or "?")
    return (False, None, None)


async def _image_create__store_blob(c):
    c.raw: bytes = c.result.raw
    c.sha256 = ""
    try:
        if c.blob_store is not None:
            c.sha256 = await c.blob_store.put(data=c.raw)
    except Exception:
        log.exception("image_create: blob store put failed")
    try:
        if c.sha256 and c.media_store is not None:
            await c.media_store.save(
                obj=MediaObject(
                    sha256=c.sha256,
                    media_type=c.result.media_type or ("image/png"),
                    size=len(c.raw),
                    source="generated",
                    description=c.prompt,
                    title=c.prompt[:80] or "generated image",
                    provenance={
                        "prompt": c.prompt,
                        "title": c.prompt[:80] or "generated image",
                        "description": c.prompt,
                        "provider": c.result.provider or "",
                        "model": "",
                        "aspect_ratio": c.image_size.aspect_ratio if c.image_size else None,
                        "platform": c.room.platform,
                        "conversation_id": c.conversation_id,
                    },
                    created_at_ms=int(datetime.now(UTC).timestamp() * 1000),
                )
            )
    except Exception:
        log.exception("image_create: media_store save failed")
    c.caption = ""
    c.media_type = c.result.media_type or "image/png"
    c.filename = f"nora-generated-{int(datetime.now(UTC).timestamp())}." + (
        "gif" if c.media_type == "image/gif" else "png"
    )
    c.media_blobs: tuple[MediaBlob, ...] = ()
    if c.sha256:
        c.media_blobs = (
            MediaBlob(
                sha256=c.sha256, media_type=c.media_type, size=len(c.raw), filename=c.filename
            ),
        )
    c.held_before = c.deliverer.held_count
    c.sent = await c.deliverer.deliver(
        c.caption,
        source="tool",
        attachments=(
            OutboundAttachment(content=c.raw, media_type=c.media_type, filename=c.filename),
        ),
        record_text=(f"[image {c.sha256[:HANDLE_CHARS]}]") if c.sha256 else "[generated image]",
        record_metadata={
            "media": {"provider": c.result.provider, "type": "image", "sha256": c.sha256}
        },
        media_blobs=c.media_blobs,
    )
    c.status = _send_status(c.deliverer, sent=c.sent, held_before=c.held_before)
    if c.status == HELD:
        return (
            True,
            None,
            {
                "status": "held_for_review",
                "note": "The image is ready. " + held_note(
                    c.deliverer, "Delivery is on hold. Do not make it again."),
            },
        )
    if not c.sent:
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": "I made the image but couldn't send it to this chat. " + unsent_note(
                    c.deliverer, "Say so plainly, and do not pretend it arrived."),
            },
        )
    return (False, None, None)


async def _image_create__out(c):
    return (
        True,
        None,
        {
            "status": "ok",
            "handle": c.sha256[:HANDLE_CHARS] if c.sha256 else "",
            ("sent"): True,
            "note": c._made_note(
                "The picture is already in this chat. The handle is "
                "your own record of it: never quote it, and paste no link, including one from an "
                "earlier message."
            ),
        },
    )


async def _image_create__artifact(c):
    c.artifact = c.result.artifact or ""
    if c.artifact.startswith("data:image/"):
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I made the image but couldn't host "
                    "it. Say so plainly rather than describing it."
                ),
            },
        )
    return (
        True,
        None,
        {
            "status": "ok",
            "url": c.artifact,
            "note": c._made_note(
                "The picture was not attached here; this link is the picture, so share it."
            ),
        },
    )


async def _image_create__empty(c):
    if c.result.status == "nothing_found":
        return (
            True,
            None,
            {
                "status": "nothing_found",
                "note": (
                    "I couldn't make that image: the "
                    "provider turned the prompt away. Say it could not be made, without guessing "
                    "why, or "
                    "try changing the wording."
                ),
            },
        )
    c.reason = c.result.reason or "unavailable"
    c.note = {
        "quota": (
            "I've hit my image quota or spending limit. Say so plainly, without guessing when "
            "it resets."
        ),
        "auth": (
            "My image generation login or key isn't working. Miles needs to re-authorise it "
            "before I can make more."
        ),
        "rate_limited": "I'm making too many right now; try again in a bit.",
        "down": "The image service is having trouble right now; try again in a bit.",
    }.get(c.reason, "I can't make images right now. Say so plainly.")
    return (True, None, {"status": "unavailable", "note": c.note})
