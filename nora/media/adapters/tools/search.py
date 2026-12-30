from __future__ import annotations

import logging
import mimetypes
from typing import Literal

from nora.agent.security import scan_identifiers
from nora.agent.toolkit.files import _handle_hex
from nora.agent.toolkit.media import (
    _MEDIA_SEARCH_MAX_DAYS,
    _MS_PER_DAY,
    _ROOM_EXCERPT_CHARS,
    _stored_reading,
)
from nora.agent.toolkit.results import HELD, NOBODY_WAITS, _send_status, unsent_note
from nora.agent.toolkit.rooms import note_this_room
from nora.agent.toolkit.transcript import _strip_media_markers
from nora.domain.media import (
    HANDLE_CHARS,
    LIBRARY_SOURCES,
    MediaObject,
    Sighting,
    label_from_media_type,
    reading_matches,
    room_photos,
    room_sightings,
)
from nora.domain.ports import (
    MediaObjectStore,
    OutboundAttachment,
)
from nora.memory import note_beside, note_rooms, remember_tool_words

log = logging.getLogger("nora.tools")


def _make_media_search(deps):
    media_store = deps.media_store
    _in_library = deps._in_library
    clearance_now = deps.clearance
    _media_search_room = _make__media_search_room(deps)
    _now_ms = deps._now_ms

    async def media_search(
        query: str = "",
        scope: Literal["library", "room"] = "library",
        days: int = 0,
    ) -> dict:
        """Find stored media. Use this when somebody asks you to resend an
        image you made or fetched, or to find photos sent in this chat that
        are out of view.

        It reaches back days, and nothing is regenerated.

        Returns `status`: ok or unavailable, with a `note` on how to report it.

        Args:
            query: Words from the prompt, title or description. Empty returns
                the most recent media.
            scope: `library` is media you made or fetched. `room` is photos and
                clips people sent in this chat, never another chat's.
            days: How far back to look, 1 to 90. Empty is no limit for `library`
                and 90 for `room`.
        """
        note_beside()  # Until something is found, it tells nothing of any.
        if media_store is None:
            return {
                "status": "unavailable",
                "note": "I can't look up my stored media right now. Say "
                "so plainly, and do not invent an image.",
            }
        span = min(days, _MEDIA_SEARCH_MAX_DAYS) if days > 0 else 0
        if scope == "room":
            note_this_room(deps)
            return await _media_search_room(
                media_store,
                query,
                span or _MEDIA_SEARCH_MAX_DAYS,
            )
        unreadable = {
            "status": "unavailable",
            "note": "I can't look up my media right now. Say so plainly, "
            "and do not say there is nothing.",
        }
        try:
            clearance = await clearance_now()
            if clearance is None or not clearance.rooms:
                return unreadable
            # Search only media Nora generated or fetched. Member uploads stay scoped to their room.
            found = await media_store.lookup_search(
                query=query,
                rooms=clearance.rooms,
                limit=10,
                sources=LIBRARY_SOURCES,
                since_ms=_now_ms() - span * _MS_PER_DAY if span else 0,
            )
        except Exception:
            log.exception("media_search: library read failed")
            return unreadable
        if not found.available:
            return unreadable
        shown = [o for o in found.objects.values() if _in_library(o, clearance)]
        _report_kept_back(found.objects, shown)
        if shown:
            note_rooms({obj.room for obj in shown if obj.room})
        # What the search could not look at, or the guard kept back, is not «none».
        if not shown and (clearance.unread or found.objects):
            return unreadable
        results = [
            {
                "handle": obj.handle,
                "title": obj.title or obj.description[:80],
                "prompt": obj.prompt,
                "created_at_ms": obj.created_at_ms,
            }
            for obj in shown
        ]
        # Adapt reporting guidance to whether anything matched.
        note = (
            "Say plainly what each result is, and never claim an image the list does not hold."
            if results
            else "Nothing in the library matched. Say so, and never claim an "
            "image exists that the search did not return."
        )
        if clearance.unread or len(shown) < len(found.objects):
            note += (
                " I could not look at everything, so there may be more than these. "
                "Do not say these are all."
            )
        return {"status": "ok", "results": results, "note": note}

    return media_search


def _report_kept_back(found, shown) -> None:
    """The store searched within the clearance, so a row the guard keeps back is a fault."""
    if len(shown) < len(found):
        log.error("media library: the guard kept back %d rows", len(found) - len(shown))


def _make__media_search_room(deps):
    content_checks = deps.content_checks
    room = deps.room
    store = deps.store
    _now_ms = deps._now_ms
    _room_result = _make__room_result(deps)
    bound_conversation_id = deps.bound_conversation_id

    async def _media_search_room(
        index: MediaObjectStore,
        query: str,
        span: int,
    ) -> dict:
        """Search member uploads scoped to this room."""
        unreadable = {
            "status": "unavailable",
            "note": "I can't look through the photos sent here right now. Say "
            "so plainly, and do not say there are none.",
        }
        if not room.platform:
            # A background run with no room (a Dreamer unit keyed by name): its
            # conversation slot is a key, not a chat, so there is nothing to
            # look through and an empty answer would be a false «none».
            return {
                "status": "unavailable",
                "note": "There is no chat in this run to look through. Say so "
                "plainly, and do not say there are no photos.",
            }
        try:
            reach = await room_sightings(
                store,
                platform=room.platform,
                conversation_id=bound_conversation_id,
                now_ms=_now_ms(),
                days=span,
                closed=await deps.closed_lines(),
            )
            photos = room_photos(reach.sightings)
            look = await index.lookup(
                sha256s=tuple(p.sha256 for p in photos),
            )
        except Exception:
            log.exception("media_search: room media read failed")
            return unreadable
        if not look.available:
            return unreadable
        results: list[dict[str, object]] = []
        unread = given_up = 0
        asked = bool(query.strip())
        for photo in photos:
            if photo.sha256 in look.revoked:
                continue
            obj = look.objects.get(photo.sha256)
            read = obj is not None and obj.comprehended
            # Screen the whole reading as in media_fetch. Exclude screened readings from matching so
            # a hit cannot confirm withheld content.
            hidden = (
                obj is not None
                and read
                and (
                    scan_identifiers(_stored_reading(obj), content_checks=content_checks)
                    is not None
                )
            )
            if not asked:
                results.append(_room_result(photo, obj, hidden=hidden))
            elif read and not hidden and obj is not None and reading_matches(obj, query):
                results.append(_room_result(photo, obj, hidden=False))
            elif not read:
                # A photo nothing has read cannot match words; count it so
                # «no match» is not heard as «no such photo».
                if obj is not None and obj.reading_given_up:
                    given_up += 1
                else:
                    unread += 1
        shown = results[:10]
        note = (
            "Photos people sent in this chat, newest first. Each description is "
            "a vision model's notes, how it looks and not a fact. Say what you "
            "found and never claim a photo this list does not hold. Do not name "
            "who sent one."
            if shown
            else "No stored photo description matched. If you need a photo someone posted, "
            "read this chat's image messages with transcript_read."
        )
        if unread:
            note += (
                f" {unread} photo(s) in this period have not been read yet, so "
                "a word search could not match them. Say so if it matters."
            )
        if given_up:
            note += (
                f" {given_up} photo(s) in this period could not be read, so what they show "
                "is unknown. Say so if it matters, and do not say they show nothing."
            )
        out: dict[str, object] = {
            "status": "ok",
            "scope": "room",
            "days": span,
            "results": shown,
            "note": note,
        }
        if reach.truncated:
            # The row cap cut the read short: the newest items were searched
            # and older ones were not, so an empty or short list is not «none».
            out["truncated"] = True
            out["note"] = (
                f"{note} This chat has more sent media than one search reads, so "
                "only the newest was searched and older media was NOT. Do not "
                "say a photo does not exist; say the search did not reach that "
                "far back."
            )
        return out

    return _media_search_room


def _make__room_result(deps):
    import nora.location as _w_location

    _been_iso = _w_location.wire.been_iso_impl(deps)

    def _room_result(
        photo: Sighting,
        obj: MediaObject | None,
        *,
        hidden: bool,
    ) -> dict[str, object]:
        """Describe a room photo by marker, kind and time."""
        entry: dict[str, object] = {
            "handle": photo.handle,
            "kind": label_from_media_type(photo.media_type),
            "sent": _been_iso(photo.sent_ms),
        }
        if obj is None or not obj.comprehended:
            entry["read"] = False
            entry["why"] = (
                "could not be read" if obj is not None and obj.reading_given_up
                else "not read yet"
            )
        elif hidden:
            entry["withheld"] = True
        else:
            entry["title"] = obj.title
            # A video's reading lives in `content` (timecoded) with an empty
            # `description`, so the excerpt falls back to it: without it the
            # model would see a clip that matched a word and nothing saying why.
            text = obj.description or obj.content[:_ROOM_EXCERPT_CHARS]
            if text:
                entry["description"] = text
            remember_tool_words(obj.title, text)
        return entry

    return _room_result


def _make_send_media(deps):
    blob_store = deps.blob_store
    deliverer = deps.deliverer
    media_store = deps.media_store
    _in_library = deps._in_library
    clearance_now = deps.clearance

    gif_candidates = deps.gif_candidates
    giphy_source = deps.giphy_source
    gif_query = deps.gif_query

    async def send_media(handle: str, caption: str, quote) -> dict:
        if giphy_source is not None and handle in gif_candidates:
            return await _deliver_gif(
                giphy_source, gif_candidates[handle], gif_query[0], caption, deliverer, quote=quote,
            )
        caption = _strip_media_markers(caption)
        if media_store is None or blob_store is None:
            return {
                "status": "unavailable",
                "note": "I can't send stored media right now. Say so plainly.",
            }
        hex_handle = _handle_hex(handle)
        if len(hex_handle) < HANDLE_CHARS:
            return {
                "status": "nothing_found",
                "note": "That doesn't look like a media handle I have. Say "
                "you can't find it rather than guessing.",
            }
        unreadable = {
            "status": "unavailable",
            "note": "I can't look up my media right now. Say so plainly.",
        }
        try:
            clearance = await clearance_now()
            if clearance is None or not clearance.rooms:
                return unreadable
            found = await media_store.lookup_prefix(
                handle=hex_handle, rooms=clearance.rooms, sources=LIBRARY_SOURCES)
        except Exception:
            log.exception("message_send: library read failed")
            return unreadable
        if not found.available:
            return unreadable
        ours = [o for o in found.objects.values() if _in_library(o, clearance)]
        _report_kept_back(found.objects, ours)
        if len(ours) > 1:
            # Collision: NEVER pick the first silently (the case `media_fetch`'s
            # `ambiguous` already guards against).
            return {
                "status": "ambiguous",
                "code": hex_handle,
                "could_be": sorted(o.sha256[:HANDLE_CHARS] for o in ours),
                "note": "More than one media object has that code. Ask which one they mean.",
            }
        meta = next(iter(ours), None)
        if meta is None:
            if clearance.unread or found.objects:
                return unreadable
            return {
                "status": "nothing_found",
                "note": "I don't have an image with that handle. Say you "
                "can't find it rather than guessing.",
            }
        try:
            raw = await blob_store.get(key=meta.sha256)
        except Exception:
            log.exception("message_send: blob get failed")
            raw = None
        if raw is None:
            return {
                "status": "unavailable",
                "note": "I found the record but not the image bytes. Say so plainly.",
            }
        media_type = meta.media_type or "image/png"
        # The extension follows the bytes: a stored clip sent as `.png` is shown by Discord as a
        # broken picture rather than a video.
        filename = f"nora-media-{meta.handle}{mimetypes.guess_extension(media_type) or '.bin'}"
        # Match label_for so a shared index never presents a fetched video as an image.
        top, _, _ = media_type.partition("/")
        modality = top if top in ("image", "video", "audio") else "file"
        held_before = deliverer.held_count
        sent = await deliverer.deliver(
            caption,
            source="tool",
            quote=quote,
            attachments=(
                OutboundAttachment(
                    content=raw,
                    media_type=media_type,
                    filename=filename,
                ),
            ),
            record_text=f"{caption.strip()} [{modality} {meta.handle}] (resent)".strip(),
            record_metadata={"media": {"type": modality, "sha256": meta.sha256, "resent": True}},
        )
        status = _send_status(deliverer, sent=sent, held_before=held_before)
        if status == HELD:
            return {
                "status": "held_for_review",
                "note": "I found it. Delivery is on hold. Do not resend.",
            }
        if not sent:
            return {
                "status": "unavailable",
                "note": "I found the image but couldn't send it to this chat. Say so plainly.",
            }
        return {"status": "ok", "handle": meta.handle}

    return send_media


async def _deliver_gif(
    giphy_source, candidate, query: str, caption: str, deliverer, *, quote=None,
) -> dict:
    attachment = await giphy_source.fetch(candidate=candidate)
    if attachment is None:
        raise RuntimeError("GIF unavailable; reply in words instead.")
    # A caption is visible reply text exactly as `reply_send`'s is, so it
    # gets the same hard strip: a media marker the model quoted
    # (`[image a3f2c1]`, `[cover image …]`) never reaches the room.
    caption = _strip_media_markers(caption)
    record_text = f"{caption.strip()} [GIF: {query or candidate.title}]".strip()
    held_before = deliverer.held_count
    sent = await deliverer.deliver(
        caption,
        source="tool",
        quote=quote,
        attachments=(attachment,),
        record_text=record_text,
        record_metadata={
            "media": {"provider": candidate.provider, "id": candidate.id, "type": "gif"}
        },
    )
    # A HOLD must not raise. The raise below tells the model the GIF failed and to
    # "reply in words instead" — but a hold holds the words too, so the fallback
    # would be a second held send and another model call: a loop.
    status = _send_status(deliverer, sent=sent, held_before=held_before)
    if status == "unavailable":
        return {"status": "unavailable", "note": "This pass cannot deliver a reply."}
    if status == HELD:
        return {
            "status": "held_for_review",
            "note": "The GIF is chosen. Delivery is on hold. Do not replace it with text.",
        }
    if not sent:
        if unsent_note(deliverer, "") == NOBODY_WAITS:
            return {"status": "refused", "note": NOBODY_WAITS}
        raise RuntimeError("GIF delivery failed; reply in words instead.")
    return {"status": "ok"}
