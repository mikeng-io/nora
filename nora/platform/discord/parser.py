"""Normalize Discord guild messages and ignore direct messages. Bridge-only observations never
invent messages. Without source time use occurred_ms=None and unknown time quality. Only the bridge
can attach a position from the dispatch session."""

from __future__ import annotations

import dataclasses
import logging
import re
from typing import Any, Protocol

from ...domain.media import MediaRef, label_for, render_placeholder
from ...domain.models import EditTarget, NormalizedMessage, Quote, Touch
from .observation_parser import (
    parse_discord_channel_update,
    parse_discord_member_add,
    parse_discord_member_remove,
    parse_discord_member_update,
    parse_discord_message_metadata,
    parse_discord_pin_message,
    parse_discord_pins_update,
    parse_discord_poll_close,
    parse_discord_poll_definition,
    parse_discord_poll_vote,
    parse_discord_reaction_clear,
    parse_discord_role_update,
    parse_discord_scheduled_event,
    parse_discord_scheduled_event_user,
    parse_discord_thread_create,
    parse_discord_thread_delete,
    parse_discord_thread_update,
)
from .self_id import is_bot
from .snowflake import timestamp_ms as _timestamp_ms

log = logging.getLogger("nora.discord.parser")

__all__ = [
    "parse_discord_channel_update",
    "parse_discord_delete",
    "parse_discord_edit",
    "parse_discord_member_add",
    "parse_discord_member_remove",
    "parse_discord_member_update",
    "parse_discord_message",
    "parse_discord_message_metadata",
    "parse_discord_pin_message",
    "parse_discord_pins_update",
    "parse_discord_poll_close",
    "parse_discord_poll_definition",
    "parse_discord_poll_vote",
    "parse_discord_reaction",
    "parse_discord_reaction_clear",
    "parse_discord_role_update",
    "parse_discord_scheduled_event",
    "parse_discord_scheduled_event_user",
    "parse_discord_thread_create",
    "parse_discord_thread_delete",
    "parse_discord_thread_update",
]


class _DiscordUser(Protocol):
    id: int
    display_name: str


class _DiscordGuild(Protocol):
    id: int


class _DiscordChannel(Protocol):
    id: int


class _DiscordAttachment(Protocol):
    id: int
    content_type: str | None
    filename: str
    size: int
    url: str

    def is_voice_message(self) -> bool: ...


class _DiscordMessageReference(Protocol):
    # `resolved` is `Message | DeletedReferencedMessage | None`; only two attributes are read.
    resolved: object


class _DiscordMessage(Protocol):
    id: int
    author: _DiscordUser
    guild: _DiscordGuild | None
    channel: _DiscordChannel
    content: str
    mentions: list[_DiscordUser]
    attachments: list[_DiscordAttachment]
    reference: _DiscordMessageReference | None
    # Read optional fields structurally for turns without text or attachments.
    stickers: list[object]
    embeds: list[object]


def _media_ref(att: _DiscordAttachment) -> MediaRef:
    # Keep the CDN URL: an attachment ID cannot rebuild it. Its host is validated before fetching.
    return MediaRef(
        platform_id=str(att.id),
        media_type=att.content_type or "",
        filename=att.filename or None,
        size=att.size if isinstance(att.size, int) else None,
        voice_note=att.is_voice_message(),
        fetch_token=f"attachment:{att.url}" if att.url else "",
    )


# Keep Lottie stickers as JSON animations because their bytes are not images.
_STICKER_MEDIA_TYPE = {
    "png": "image/png",
    "apng": "image/apng",
    "gif": "image/gif",
    "lottie": "application/json",
}


def _sticker_ref(item: object) -> MediaRef | None:
    """Ignore sticker names because administrators can inject arbitrary text."""
    sticker_id = getattr(item, "id", None)
    fmt = getattr(getattr(item, "format", None), "name", None)
    if not isinstance(sticker_id, int) or not isinstance(fmt, str):
        return None
    return MediaRef(
        platform_id=str(sticker_id),
        media_type=_STICKER_MEDIA_TYPE.get(fmt, ""),
        fetch_token=f"sticker:{sticker_id}:{fmt}",
        sticker=True,
    )


_MENTION_TOKEN = re.compile(r"<@!?(\d+)>")


def _resolve_inbound_mentions(content: str, mentions: list[_DiscordUser]) -> str:
    """Use SDK-resolved identities to replace wire mentions with display names."""
    if not mentions:
        return content
    names = {str(u.id): (u.display_name or "someone") for u in mentions}

    def _sub(m: re.Match[str]) -> str:
        name = names.get(m.group(1))
        # An id missing from `mentions` keeps its raw token rather than a guessed name.
        return f"@{name}" if name is not None else m.group(0)

    return _MENTION_TOKEN.sub(_sub, content)


def _body_parts(message: _DiscordMessage, refs: tuple[MediaRef, ...]) -> list[str]:
    """Preserve placeholders so turns without text remain visible."""
    parts = []
    text = _resolve_inbound_mentions(message.content or "", message.mentions).strip()
    if text:
        parts.append(text)
    parts += [render_placeholder(label_for(ref)) for ref in refs]
    if parts:
        return parts
    # Nothing rendered yet — so this is one of the content-less turns. Bare placeholders only: a
    # poll's contents would be a claim about something Nora has not read.
    if getattr(message, "poll", None) is not None:
        parts.append("[poll]")
    elif getattr(message, "message_snapshots", None):
        parts.append("[forwarded message]")
    elif getattr(message, "embeds", None):
        parts.append("[embed]")
    return parts


def _quoted(reference: _DiscordMessageReference | None) -> Quote | None:
    """Return None when Discord supplies no usable parent, including a deleted message."""
    if reference is None:
        return None
    resolved = reference.resolved
    author = getattr(resolved, "author", None)
    content = getattr(resolved, "content", None)
    resolved_id = getattr(resolved, "id", None)
    if author is None or content is None or resolved_id is None:
        return None
    return Quote(
        author_id=str(author.id), text=str(content).strip(), quoted_ts=_timestamp_ms(resolved_id)
    )


def parse_discord_message(
    message: _DiscordMessage | None, *, own_id: str
) -> NormalizedMessage | None:
    try:
        if message is None:
            return None
        if message.guild is None:
            return None  # DM — out of scope in v1
        if str(message.author.id) == own_id:
            return None  # Exclude self echoes.

        refs = tuple(_media_ref(a) for a in message.attachments)
        stickers = tuple(
            r for r in (_sticker_ref(s) for s in getattr(message, "stickers", None) or ())
            if r is not None
        )
        refs = (*refs, *stickers)
        parts = _body_parts(message, refs)
        if not parts:
            return None  # no usable body

        # The room is the parent channel, forum posts included; the thread is kept for replies.
        parent_id = getattr(message.channel, "parent_id", None)
        room_id = parent_id if parent_id is not None else message.channel.id
        return NormalizedMessage(
            platform="discord",
            conversation_id=f"{message.guild.id}/{room_id}",
            conversation_type="group",
            sender_id=str(message.author.id),
            sender_name=message.author.display_name or None,
            timestamp=_timestamp_ms(message.id),
            body=" ".join(parts),
            # Reconstruct parsed fields because discord.py exposes no original payload here.
            raw={
                "id": message.id,
                "author_id": message.author.id,
                "guild_id": message.guild.id,
                "channel_id": message.channel.id,
                "content": message.content,
                "attachment_ids": [a.id for a in message.attachments],
                "sticker_ids": [
                    getattr(s, "id", None) for s in getattr(message, "stickers", None) or ()
                ],
            },
            mentions=frozenset(str(u.id) for u in message.mentions),
            # discord.py's own flag, true for @everyone and @here and only when the sender may
            # use them; the text alone never counts.
            tags_everyone=getattr(message, "mention_everyone", False) is True,
            by_bot=is_bot(message.author), quote=_quoted(message.reference),
            media=refs,
            thread="" if parent_id is None else str(message.channel.id),
            # The snowflake, which is the ONLY way Discord's reaction endpoint
            # will accept a target — `(author, timestamp)` cannot reconstruct
            # it, because `snowflake.timestamp_ms` throws the low 22 bits away.
            message_id=str(message.id),
        )
    except Exception:
        log.exception("unparseable discord message, skipping")
        return None


def parse_discord_edit(
    message: _DiscordMessage | None, *, own_id: str
) -> NormalizedMessage | None:
    """Ignore updates without edited_at before custody because previews can race the original write.
    Discord keeps the original ID on edits. Ingest handles repeated timestamps on later updates."""
    edited_at = getattr(message, "edited_at", None) if message is not None else None
    if edited_at is None:
        return None
    parsed = parse_discord_message(message, own_id=own_id)
    if parsed is None or message is None:
        return None
    try:
        ts = int(edited_at.timestamp() * 1000)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None
    return dataclasses.replace(
        parsed, timestamp=ts, edit_of=EditTarget(message_id=str(message.id)),
    )


def parse_discord_reaction(
    payload: Any, *, own_id: str, removed: bool, room_channel_id: str | None = None,
) -> NormalizedMessage | None:
    """Use raw events to cover messages outside the SDK cache. Zero signals a missing reaction time
    so ingest can stamp arrival."""
    try:
        guild_id = getattr(payload, "guild_id", None)
        if guild_id is None:
            return None
        user_id = str(getattr(payload, "user_id", "") or "")
        if not user_id or user_id == own_id:
            return None
        emoji = str(getattr(payload, "emoji", "") or "")
        message_id = str(getattr(payload, "message_id", "") or "")
        if not emoji or not message_id:
            return None
        channel_id = getattr(payload, "channel_id", None)
        room_id = room_channel_id if room_channel_id is not None else channel_id
        return NormalizedMessage(
            platform="discord",
            conversation_id=f"{guild_id}/{room_id}",
            conversation_type="group",
            thread="" if room_channel_id is None else str(channel_id),
            sender_id=user_id, sender_name=None, timestamp=0, body="",
            raw={"message_id": message_id, "guild_id": guild_id,
                 "channel_id": channel_id, "user_id": user_id, "emoji": emoji,
                 "removed": removed},
            touch=Touch(kind="reaction", target=EditTarget(message_id=message_id),
                        emoji=emoji, removed=removed),
            by_bot=is_bot(getattr(payload, "member", None)),  # absent where one is taken back
        )
    except Exception:
        log.exception("unparseable discord reaction, skipping")
        return None


def parse_discord_delete(
    payload: Any, *, room_channel_id: str | None = None,
) -> NormalizedMessage | None:
    """Leave sender empty because Discord omits the deleting actor. Exclude bulk moderation purges
    from individual withdrawals."""
    try:
        guild_id = getattr(payload, "guild_id", None)
        if guild_id is None:
            return None
        message_id = str(getattr(payload, "message_id", "") or "")
        if not message_id:
            return None
        channel_id = getattr(payload, "channel_id", None)
        room_id = room_channel_id if room_channel_id is not None else channel_id
        return NormalizedMessage(
            platform="discord",
            conversation_id=f"{guild_id}/{room_id}",
            conversation_type="group",
            thread="" if room_channel_id is None else str(channel_id),
            sender_id="",
            sender_name=None,
            timestamp=0,
            body="",
            raw={"message_id": message_id, "guild_id": guild_id,
                 "channel_id": channel_id},
            touch=Touch(kind="delete", target=EditTarget(message_id=message_id)),
        )
    except Exception:
        log.exception("unparseable discord delete, skipping")
        return None
