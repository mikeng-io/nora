"""Normalize Instagram messages and updates. Edits lack sender identity, so leave the sender empty
for ingest to resolve from the recorded target and check self authorship. Skip malformed events so
one bad message cannot stop the stream."""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import replace

from ...domain.instagram_links import is_handle, link_shape, parse_link
from ...domain.media import MediaRef, label_for, render_placeholder
from ...domain.models import EditTarget, NormalizedMessage, Quote, Touch
from .ids import conversation_id_for, fbid_form, is_everyone_mention, is_person_mention

log = logging.getLogger("nora.instagram.parser")

# Map media kinds locally because the wire omits MIME types, so the subtype stays `*`. `animated`
# becomes sticker=True; `one_time` is absent because its kind is unknown, so it renders [file].
_MEDIA_TYPE_BY_KIND = {
    "image": "image/*",
    "video": "video/*",
    "audio": "audio/*",
}


def _media_ref(media: dict) -> MediaRef | None:
    """Leave voice_note false because shared songs look identical to spoken audio."""
    kind = media.get("kind")
    if not isinstance(kind, str) or not kind:
        return None
    # View-once has no URL and must stay unfetchable because fetching marks it seen.
    url = media.get("url")
    fbid = media.get("attachment_fbid")
    return MediaRef(
        # A STRING on the wire (`inbound.go`'s `AttachmentFBID string`), so a
        # number here is a contract drift and not something to coerce quietly.
        platform_id=fbid if isinstance(fbid, str) else "",
        media_type=_MEDIA_TYPE_BY_KIND.get(kind, ""),
        sticker=(kind == "animated"),
        # Mark URL-backed attachments explicitly because IDs alone cannot recover their URL.
        fetch_token=f"attachment:{url}" if isinstance(url, str) and url else "",
    )


# Use the same link parser as instagram_read so tool and transcript agree.
_is_handle = is_handle


def _shared_target(target_url: object, author: str = "") -> tuple[str, str]:
    """Derive shared item kind from the path because no other wire field supplies it."""
    if not isinstance(target_url, str) or not target_url.strip():
        return "post", ""
    kind = link_shape(target_url, story_ring=False)
    if kind not in ("reel", "post", "story"):
        # A profile link, an unknown path, or no path at all: the label this
        # renders is `post` for those, with no link.
        return "post", ""
    # Rebuild the link from validated segments, never pass it through: the raw query can carry the
    # story owner's igid.
    link = parse_link(target_url)
    if link is None or link.kind != kind:
        return kind, ""
    # A story's username segment must be the delta's author, so an igid-shaped path renders no name.
    if kind == "story" and link.key.lower() != author.strip().lstrip("@").lower():
        return kind, ""
    return kind, link.url


# Require space or end after Latin punctuation to protect domains and decimals. Chinese sentences
# need no separating space. Keep closing quotes with the sentence.
_SENTENCE_END = re.compile(
    r"[.!?]+[\"'\u201d\u2019\u300d\u300f\uff09)]*(?=\s|$)"
    r"|[\u3002\uff01\uff1f]+[\"'\u201d\u2019\u300d\u300f\uff09)]*"
    r"|\n"
)

# Cap excerpts by characters because even one sentence can span hundreds of characters.
_CAPTION_EXCERPT_MAX = 160

# Require substantive letters or digits before stopping so tags and emoji alone cannot consume the
# excerpt.
_CAPTION_EXCERPT_MIN_TEXT = 40

#: A `#tag` or an `@mention`, which the minimum does not count.
_TAG_OR_MENTION = re.compile(r"[#@][^\s#@]+")

#: What marks an excerpt as cut: the one character that says «there is more
#: of this caption than the line shows». A trailing `...` or `…` the
#: caption already had is dropped first, so there is only ever one.
_ELLIPSIS = "\u2026"
_TRAILING_ELLIPSIS = re.compile(r"(?:\.{3,}|\u2026)+$")

#: Code points that continue the character before them: a zero width
#: joiner, a variation selector, a skin tone, a keycap, a tag character.
#: A cut before one of these, or just after a joiner, would split an emoji.
_ZWJ = "\u200d"


def _continues_previous(ch: str) -> bool:
    cp = ord(ch)
    return (
        ch == _ZWJ
        or 0xFE00 <= cp <= 0xFE0F          # variation selectors
        or 0x1F3FB <= cp <= 0x1F3FF        # skin tone modifiers
        or 0xE0020 <= cp <= 0xE007F        # tag characters (subdivision flags)
        or cp == 0x20E3                    # combining keycap
        or unicodedata.category(ch).startswith("M")
    )


def _is_regional_indicator(ch: str) -> bool:
    return 0x1F1E6 <= ord(ch) <= 0x1F1FF


def _hard_cut(text: str, limit: int) -> str:
    """Back up to a complete emoji boundary before truncating."""
    i = limit
    while 0 < i < len(text) and (_continues_previous(text[i]) or text[i - 1] == _ZWJ):
        i -= 1
    if 0 < i < len(text) and _is_regional_indicator(text[i]):
        run = 0
        while run < i and _is_regional_indicator(text[i - 1 - run]):
            run += 1
        if run % 2:
            i -= 1
    return text[:i]


def _real_text_length(text: str) -> int:
    """Count letters and digits after removing tags and mentions."""
    return sum(1 for ch in _TAG_OR_MENTION.sub(" ", text) if ch.isalnum())


def _caption_excerpt(caption: str) -> str:
    """Keep enough sentences to meet the text minimum within the character bound."""
    text = caption.strip()
    cut = False
    for end in _SENTENCE_END.finditer(text):
        head = text[:end.end()].rstrip()
        if len(head) >= _CAPTION_EXCERPT_MAX or (
            _real_text_length(head) >= _CAPTION_EXCERPT_MIN_TEXT
        ):
            if text[end.end():].strip():
                text, cut = head, True
            break
    if len(text) > _CAPTION_EXCERPT_MAX:
        window = text[:_CAPTION_EXCERPT_MAX]
        space = window.rfind(" ")
        # Prefer a space only in the latter half to avoid losing most of a long unspaced caption
        # after a short prefix.
        if space >= _CAPTION_EXCERPT_MAX // 2:
            text = window[:space]
        else:
            text = _hard_cut(text, _CAPTION_EXCERPT_MAX)
        cut = True
    if not cut:
        return text
    return _TRAILING_ELLIPSIS.sub("", text.rstrip()).rstrip() + _ELLIPSIS


def _shared_line(shared: object) -> tuple[str, str, str]:
    """Quote third-party captions so they cannot appear to be member speech or instructions."""
    # An empty mapping cannot establish a share. Present keys with empty values still establish a
    # shared item.
    if not isinstance(shared, dict) or not shared:
        return "", "", ""
    raw_author = str(shared.get("author") or "").strip().lstrip("@")
    kind, link = _shared_target(shared.get("target_url"), raw_author)
    # Restrict author text to handle syntax because it sits inside a parsed transcript bracket.
    author = raw_author if _is_handle(raw_author) else ""
    caption = str(shared.get("caption") or "").strip()
    if not caption:
        # `title` is sometimes the only text on the delta — the library
        # declares both, so either may carry it.
        caption = str(shared.get("title") or "").strip()
    # Remove untrusted brackets so captions cannot forge media placeholders.
    caption = caption.replace("[", "(").replace("]", ")")
    # Shorten only linked captions because the reader needs a way to retrieve omitted words.
    caption = _caption_excerpt(caption) if link else caption
    # A parsed object with no readable fields still establishes a shared post, unlike a null result.
    line = f"shared {kind}"
    # `by @author` keeps the post's author apart from the member who shared it.
    if author:
        line += f" by @{author}"
    if link:
        line += f" {link}"
    if caption:
        line += f" — {caption}"
    return f"[{line}]", kind, link



def _mentioned_ids(entries: object) -> frozenset[str]:
    """Select only person messaging IDs from structured mentions."""
    out: set[str] = set()
    if not isinstance(entries, list):
        return frozenset()
    for m in entries:
        if not isinstance(m, dict):
            continue
        if not is_person_mention(m.get("range_type")):
            continue
        fbid = fbid_form(m.get("fbid"))
        if fbid:
            out.add(fbid)
    return frozenset(out)


def _tags_everyone(entries: object) -> bool:
    """Whether any structured mention is the THREAD range, which names the whole chat."""
    return isinstance(entries, list) and any(
        isinstance(m, dict) and is_everyone_mention(m.get("range_type")) for m in entries)


def _quoted(reply_to: object) -> Quote | None:
    """Normalize the author for admission. Zero means the quote carried only a parent ID."""
    if not isinstance(reply_to, dict):
        return None
    ts = reply_to.get("timestamp_ms")
    return Quote(
        author_id=fbid_form(reply_to.get("sender_fbid")),
        text=str(reply_to.get("text") or "").strip(),
        quoted_ts=ts if isinstance(ts, int) and not isinstance(ts, bool) else 0,
    )


def _parse_edit(event: dict) -> NormalizedMessage | None:
    """Use arrival for missing edit time because zero would sort first and hide the age."""
    room_id = conversation_id_for(event.get("room_id"))
    target = str(event.get("message_id") or "")
    text = str(event.get("text") or "").strip()
    if not room_id or not target or not text:
        return None
    timestamp_ms = event.get("timestamp_ms")
    return NormalizedMessage(
        platform="instagram",
        conversation_id=room_id,
        conversation_type="group",
        sender_id="",
        sender_name=None,
        timestamp=(
            timestamp_ms
            if isinstance(timestamp_ms, int) and not isinstance(timestamp_ms, bool)
            and timestamp_ms > 0
            else int(time.time() * 1000)
        ),
        body=text,
        raw=event,
        # The delta carries no mentions, so none are claimed: ingest carries
        # the original's forward (`EditTarget.mentions_known`).
        edit_of=EditTarget(message_id=target, mentions_known=False),
    )


def _parse_touch(event: dict) -> NormalizedMessage | None:
    """Leave unsend actors empty because the bridge names no sender. Require a target."""
    if event.get("from_me"):
        return None
    room_id = conversation_id_for(event.get("room_id"))
    target = str(event.get("message_id") or "")
    if not room_id or not target:
        return None
    kind = event.get("kind")
    if kind == "reaction":
        emoji = event.get("emoji")
        emoji = emoji if isinstance(emoji, str) else ""
        removed = bool(event.get("removed"))
        # Allow an absent emoji on removal because the bridge deletion event may omit it.
        if not emoji and not removed:
            return None
        touch = Touch(
            kind="reaction", target=EditTarget(message_id=target), emoji=emoji,
            removed=removed,
        )
        sender = fbid_form(event.get("sender_fbid"))
    else:
        touch = Touch(kind="delete", target=EditTarget(message_id=target))
        sender = ""
    timestamp_ms = event.get("timestamp_ms")
    return NormalizedMessage(
        platform="instagram",
        conversation_id=room_id,
        conversation_type="group",
        sender_id=sender,
        sender_name=None,
        timestamp=(
            timestamp_ms
            if isinstance(timestamp_ms, int) and not isinstance(timestamp_ms, bool)
            and timestamp_ms > 0
            else 0          # ingest stamps arrival (`nora.ingest.stages.touch`)
        ),
        body="",
        raw=event,
        touch=touch,
    )


def parse_event(event: dict) -> NormalizedMessage | None:
    try:
        if isinstance(event, dict) and event.get("kind") == "edit":
            return _parse_edit(event)
        if isinstance(event, dict) and event.get("kind") in ("reaction", "unsend"):
            return _parse_touch(event)
        if not isinstance(event, dict) or event.get("kind") != "message":
            return None                     # heartbeat / dropped are listener-level
        if event.get("from_me"):
            return None  # Exclude self echoes.
        room_id = conversation_id_for(event.get("room_id"))
        if not room_id:
            return None

        shared, kind, link = _shared_line(event.get("shared"))
        media = event.get("media")
        ref = _media_ref(media) if isinstance(media, dict) else None
        if ref is not None and shared:
            # Match the rendered share predicate. Drop linked post and reel covers because a single
            # frame can substitute for reading the item. Keep story and unlinked covers on demand
            # because the current story may no longer include the shared frame.
            ref = None if link and kind != "story" else replace(ref, on_demand=True)
        refs = (ref,) if ref is not None else ()

        parts = []
        text = str(event.get("text") or "").strip()
        if text:
            parts.append(text)
        # Place the shared item after the sender's own words and before its thumbnail to preserve
        # their order.
        if shared:
            parts.append(shared)
        # Keep placeholders last because custody rewrites the trailing run with handles.
        parts += [render_placeholder(label_for(r)) for r in refs]
        if not parts:
            return None                     # neither text nor media — nothing to ingest

        sender = event.get("sender")
        sender = sender if isinstance(sender, dict) else {}
        timestamp_ms = event.get("timestamp_ms")
        is_group = event.get("is_group")
        return NormalizedMessage(
            platform="instagram",
            conversation_id=room_id,
            # Without a group discriminator, default to group classification and let policy decide
            # admission.
            conversation_type="group" if is_group is None or is_group else "dm",
            # The MESSAGING id, never `sender.igid` and never `sender.username`
            # — choosing the wrong one of the three produces no error anywhere.
            sender_id=fbid_form(sender.get("fbid")),
            # Keep display names out of identity matching.
            sender_name=sender.get("username") or None,
            timestamp=(
                timestamp_ms
                if isinstance(timestamp_ms, int) and not isinstance(timestamp_ms, bool)
                else 0
            ),
            body=" ".join(parts),
            raw=event,
            mentions=_mentioned_ids(event.get("mentions")),
            tags_everyone=_tags_everyone(event.get("mentions")),
            quote=_quoted(event.get("reply_to")),
            media=refs,
            # Preserve the platform message ID for reaction and withdrawal targets.
            message_id=str(event.get("message_id") or ""),
        )
    except Exception:
        log.exception("unparseable instagram event, skipping")
        return None
