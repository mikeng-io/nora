"""Preserve the edit's own stanza ID and name the original in edit_of. Record reactions and deletes
beside their target. Skip malformed events because a bad message must not stop the stream."""

from __future__ import annotations

import logging

from ...domain.media import MediaRef, label_for, render_placeholder
from ...domain.models import EditTarget, NormalizedMessage, Quote, Touch
from ...domain.whatsapp_jid import lid_form, parse_jid, phone_form
from .jid import (
    conversation_id_for,
    is_broadcast,
    is_group_jid,
    is_lid_jid,
    is_newsletter,
    is_phone_jid,
    sender_form,
)

log = logging.getLogger("nora.whatsapp.parser")


def _media_ref(entry: dict) -> MediaRef:
    """Leave fetch keys empty because bridge events report media without its bytes."""
    # No filename: sender-supplied names never render, so recording one only creates a leak path.
    return MediaRef(
        platform_id="",
        media_type=str(entry.get("mimetype") or ""),
        size=(int(entry["size"]) if isinstance(entry.get("size"), int) else None),
        voice_note=bool(entry.get("voice_note")),
    )


def _mentioned_ids(entries: object) -> frozenset[str]:
    """Include phone and LID aliases because mention matching can use either form."""
    out: set[str] = set()
    if not isinstance(entries, list):
        return frozenset()
    for m in entries:
        if not isinstance(m, dict):
            continue
        phone, lid = m.get("phone"), m.get("lid")
        if isinstance(phone, str) and phone:
            out.add(phone_form(phone))
        if isinstance(lid, str) and lid:
            out.add(lid_form(lid))
        if (not phone and not lid) and isinstance(m.get("jid"), str):
            parts = parse_jid(m["jid"])
            if parts is not None and is_phone_jid(m["jid"]):
                out.add(phone_form(parts.user))
            elif parts is not None and is_lid_jid(m["jid"]):
                out.add(lid_form(parts.user))
    return frozenset(out)


def _quoted(quoted: object) -> Quote | None:
    """Normalize quote authors for admission. Zero means the parent predates the cache."""
    if not isinstance(quoted, dict):
        return None
    author_id = sender_form(
        str(quoted.get("participant_jid") or ""),
        quoted.get("participant_phone") if isinstance(quoted.get("participant_phone"), str)
        else None,
        quoted.get("participant_lid") if isinstance(quoted.get("participant_lid"), str)
        else None,
    )
    ts = quoted.get("timestamp_ms")
    return Quote(
        author_id=author_id,
        text=str(quoted.get("text") or "").strip(),
        quoted_ts=ts if isinstance(ts, int) and not isinstance(ts, bool) else 0,
    )


def _parse_touch(event: dict) -> NormalizedMessage | None:
    """Skip self, feeds and missing targets. DM touches still require ingest admission."""
    if event.get("from_me"):
        return None
    chat_jid = event.get("chat_jid")
    target = str(event.get("target_id") or "")
    if not isinstance(chat_jid, str) or not chat_jid or not target:
        return None
    if is_broadcast(chat_jid) or is_newsletter(chat_jid):
        return None
    if event.get("type") == "reaction":
        emoji = event.get("emoji")
        emoji = emoji if isinstance(emoji, str) else ""
        # A removal carries NO emoji on WhatsApp: the row records `""` and
        # `removed`, rather than guess which of the sender's reactions it was.
        touch = Touch(
            kind="reaction", target=EditTarget(message_id=target),
            emoji=emoji, removed=bool(event.get("removed")) or not emoji,
        )
    else:
        touch = Touch(kind="delete", target=EditTarget(message_id=target))
    is_group = bool(event.get("is_group")) or is_group_jid(chat_jid)
    resolved_phone = event.get("sender_phone")
    timestamp_ms = event.get("timestamp_ms")
    return NormalizedMessage(
        platform="whatsapp",
        conversation_id=conversation_id_for(
            chat_jid, resolved_phone if isinstance(resolved_phone, str) else None,
        ),
        conversation_type="group" if is_group else "dm",
        sender_id=sender_form(
            str(event.get("sender_jid") or ""),
            resolved_phone if isinstance(resolved_phone, str) else None,
            event.get("sender_lid") if isinstance(event.get("sender_lid"), str) else None,
        ),
        sender_name=event.get("push_name") or None,
        timestamp=(
            timestamp_ms
            if isinstance(timestamp_ms, int) and not isinstance(timestamp_ms, bool)
            else 0
        ),
        body="",
        raw=event,
        message_id=str(event.get("id") or ""),
        touch=touch,
    )


def parse_event(event: dict) -> NormalizedMessage | None:
    try:
        if isinstance(event, dict) and event.get("type") in ("reaction", "delete"):
            return _parse_touch(event)
        if not isinstance(event, dict) or event.get("type") != "message":
            return None                     # heartbeat / dropped are listener-level
        if event.get("from_me"):
            return None  # Exclude self echoes.
        chat_jid = event.get("chat_jid")
        if not isinstance(chat_jid, str) or not chat_jid:
            return None
        if is_broadcast(chat_jid) or is_newsletter(chat_jid):
            return None                     # a feed, not a room Nora is in

        refs = tuple(
            _media_ref(m) for m in (event.get("media") or []) if isinstance(m, dict)
        )
        parts = []
        text = str(event.get("text") or "").strip()
        if text:
            parts.append(text)
        # Keep placeholders last in media order so custody can rewrite the correct positions.
        parts += [render_placeholder(label_for(ref)) for ref in refs]
        if not parts:
            return None                     # neither text nor media — nothing to ingest

        is_group = bool(event.get("is_group")) or is_group_jid(chat_jid)
        # For a 1:1 the chat's phone comes from the event's own resolution
        # (`sender_phone` — the bridge's LID→phone map), with the user part
        # of a direct phone JID as the form that needs no map at all.
        resolved_phone = event.get("sender_phone")
        if not (isinstance(resolved_phone, str) and resolved_phone):
            parts_jid = parse_jid(chat_jid)
            resolved_phone = parts_jid.user if parts_jid and is_phone_jid(chat_jid) else None

        sender_jid = event.get("sender_jid")
        timestamp_ms = event.get("timestamp_ms")
        return NormalizedMessage(
            platform="whatsapp",
            conversation_id=conversation_id_for(chat_jid, resolved_phone),
            conversation_type="group" if is_group else "dm",
            sender_id=sender_form(
                str(sender_jid or ""),
                event.get("sender_phone") if isinstance(event.get("sender_phone"), str)
                else None,
                event.get("sender_lid") if isinstance(event.get("sender_lid"), str)
                else None,
            ),
            sender_name=event.get("push_name") or None,
            timestamp=(
                timestamp_ms
                if isinstance(timestamp_ms, int) and not isinstance(timestamp_ms, bool)
                else 0
            ),
            body=" ".join(parts),
            raw=event,
            mentions=_mentioned_ids(event.get("mentioned")),
            # The bridge read `contextInfo.nonJidMentions`; an event from before it has no key.
            tags_everyone=event.get("tags_everyone") is True,
            quote=_quoted(event.get("quoted")),
            media=refs,
            # The bridge's stanza id — what `POST /react` addresses a message
            # by, the way Discord's snowflake does. `(author, timestamp)`
            # means nothing to that endpoint.
            message_id=str(event.get("id") or ""),
            edit_of=(
                EditTarget(message_id=str(event["edit_of"]))
                if event.get("edit_of") else None
            ),
        )
    except Exception:
        log.exception("unparseable whatsapp event, skipping")
        return None
