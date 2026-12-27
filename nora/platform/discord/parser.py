"""Normalize Discord guild messages and ignore direct messages. Bridge-only observations never
invent messages. Without source time use occurred_ms=None and unknown time quality. Only the bridge
can attach a position from the dispatch session."""

from __future__ import annotations

import dataclasses
import logging
import re
from typing import Any, Protocol

from ...domain.link_commands import link_command
from ...domain.media import MediaRef, label_for, render_placeholder
from ...domain.models import EditTarget, NormalizedMessage, Quote, Touch
from ...domain.observations import (
    ArtifactPayload,
    Coverage,
    MembershipPayload,
    MessageMetadataPayload,
    Observation,
    Operation,
    PinPayload,
    PollPayload,
    ReactionPayload,
    RoomPayload,
    SourceScope,
)
from .snowflake import timestamp_ms as _timestamp_ms

log = logging.getLogger("nora.discord.parser")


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
            quote=_quoted(message.reference),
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


def parse_discord_link_command(
    message: _DiscordMessage | None, *, own_id: str
) -> NormalizedMessage | None:
    """A private message that is one of the two commands of a first account; no other private
    message is read. Its room is `@me/<channel>`, as Discord's own addresses name one."""
    try:
        if (message is None or message.guild is not None or str(message.author.id) == own_id
                or getattr(message.author, "bot", False)):
            return None
        parsed = NormalizedMessage(
            platform="discord", conversation_id=f"@me/{message.channel.id}",
            conversation_type="dm", sender_id=str(message.author.id),
            sender_name=message.author.display_name or None, timestamp=_timestamp_ms(message.id),
            body=str(message.content or "").strip(),
            raw={"id": message.id, "author_id": message.author.id,
                 "channel_id": message.channel.id},
            quote=_quoted(message.reference),
            media=tuple(_media_ref(one) for one in message.attachments),
            message_id=str(message.id))
        return parsed if link_command(parsed) is not None else None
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




def _message_scope(message: Any, account_key: str) -> SourceScope:
    """Scope to the parent room. Keep thread IDs on references and scope.thread empty."""
    parent_id = getattr(message.channel, "parent_id", None)
    room_id = parent_id if parent_id is not None else message.channel.id
    return SourceScope(
        platform="discord", account_key=account_key,
        conversation_id=f"{message.guild.id}/{room_id}")


def _event_scope(
    guild_id: Any, channel_id: Any, room_channel_id: str | None,
    account_key: str,
) -> SourceScope:
    """Honor a resolved parent for thread events and otherwise use the channel."""
    room_id = room_channel_id if room_channel_id is not None else str(
        channel_id)
    return SourceScope(
        platform="discord", account_key=account_key,
        conversation_id=f"{guild_id}/{room_id}")


def _poll_object(message_id: Any) -> str:
    return f"poll:{message_id}"


def parse_discord_poll_definition(
    message: Any, *, own_id: str, account_key: str,
) -> Observation | None:
    """Attach the poll definition to its original message envelope. Discord votes identify their
    voters."""
    poll = getattr(message, "poll", None)
    if (message is None or poll is None
            or getattr(message, "guild", None) is None
            or str(getattr(message.author, "id", "")) == own_id):
        return None
    options = tuple(
        (ref, label) for ref, label in (
            (str(getattr(a, "id", "") or ""),
             str(getattr(getattr(a, "media", None), "text", "") or ""))
            for a in getattr(poll, "answers", None) or ())
        if ref)
    if not options:
        return None
    expires = getattr(poll, "expires_at", None)
    try:
        close_ms = int(expires.timestamp() * 1000) if expires is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        close_ms = None
    return Observation(
        object_kind="poll", scope=_message_scope(message, account_key),
        object_ref=_poll_object(message.id), operation="create",
        payload=PollPayload(
            question=str(getattr(poll, "question", "") or ""),
            options=options,
            multi_select=bool(getattr(poll, "multiple", False)),
            anonymous=False, state="open", close_ms=close_ms,
            parent_ref=f"msg:{message.id}"),
        target=EditTarget(message_id=str(message.id)),
        actor_id=str(message.author.id), actor_status="known",
        occurred_ms=_timestamp_ms(message.id), time_quality="upstream")


def parse_discord_poll_close(
    message: Any, *, account_key: str,
) -> tuple[Observation, ...]:
    """Detect finalization without an edit timestamp. Keep closure separate from final counts
    because tallies do not identify voters. Zero votes is a valid result. A unique voter count is
    attached only when multiple choice is known false."""
    poll = getattr(message, "poll", None)
    if (message is None or getattr(message, "guild", None) is None
            or poll is None):
        return ()
    finalized = getattr(poll, "is_finalized", None)
    try:
        closed = bool(finalized() if callable(finalized) else finalized)
    except Exception:
        log.exception("unreadable discord poll finalization flag, skipping")
        closed = False
    if not closed:
        return ()
    expires = getattr(poll, "expires_at", None)
    try:
        close_ms = int(expires.timestamp() * 1000) if expires is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        close_ms = None
    scope = _message_scope(message, account_key)
    counts = tuple(
        (ref, count) for ref, count in (
            (str(getattr(a, "id", "") or ""), getattr(a, "vote_count", None))
            for a in getattr(poll, "answers", None) or ())
        if ref and isinstance(count, int) and not isinstance(count, bool))
    voter_count = None
    if getattr(poll, "multiple", None) is False:
        total = getattr(poll, "total_votes", None)
        if isinstance(total, int) and not isinstance(total, bool):
            voter_count = total
    obs: list[Observation] = [
        Observation(
            object_kind="poll", scope=scope,
            object_ref=_poll_object(message.id), operation="revise",
            payload=PollPayload(state="closed", close_ms=close_ms),
            target=EditTarget(message_id=str(message.id)),
            actor_status="not_applicable", time_quality="unknown")]
    if counts:
        obs.append(Observation(
            object_kind="poll", scope=scope,
            object_ref=_poll_object(message.id), operation="snapshot",
            payload=PollPayload(
                option_counts=counts, voter_count=voter_count),
            target=EditTarget(message_id=str(message.id)),
            actor_status="not_applicable", time_quality="unknown",
            coverage=Coverage(covered="option_counts")))
    return tuple(obs)


def parse_discord_poll_vote(
    payload: Any, *, own_id: str, account_key: str, added: bool,
    room_channel_id: str | None = None,
) -> Observation | None:
    """Record the voter and parent message for each answer change. Exclude DM votes and leave source
    time unknown because Discord provides none."""
    try:
        guild_id = getattr(payload, "guild_id", None)
        if guild_id is None:
            return None
        user_id = str(getattr(payload, "user_id", "") or "")
        if not user_id or user_id == own_id:
            return None
        message_id = str(getattr(payload, "message_id", "") or "")
        answer_id = getattr(payload, "answer_id", None)
        if not message_id or answer_id is None:
            return None
        return Observation(
            object_kind="poll",
            scope=_event_scope(guild_id, getattr(payload, "channel_id", ""),
                               room_channel_id, account_key),
            object_ref=_poll_object(message_id),
            operation="add" if added else "remove",
            payload=PollPayload(voter_ref=user_id, option_ref=str(answer_id)),
            target=EditTarget(message_id=message_id),
            actor_id=user_id, actor_status="known", time_quality="unknown")
    except Exception:
        log.exception("unparseable discord poll vote, skipping")
        return None


def parse_discord_reaction_clear(
    payload: Any, *, account_key: str, emoji: str = "",
    room_channel_id: str | None = None,
) -> Observation | None:
    """Clear only the named emoji or the entire set according to the event's explicit scope. The
    moderator is never named and no per-user removals are invented."""
    try:
        guild_id = getattr(payload, "guild_id", None)
        message_id = str(getattr(payload, "message_id", "") or "")
        if guild_id is None or not message_id:
            return None
        return Observation(
            object_kind="reaction",
            scope=_event_scope(guild_id, getattr(payload, "channel_id", ""),
                               room_channel_id, account_key),
            object_ref=f"msg:{message_id}", operation="clear",
            payload=ReactionPayload(
                covered_emojis=(emoji,) if emoji else ()),
            target=EditTarget(message_id=message_id),
            actor_status="not_supplied", time_quality="unknown",
            coverage=Coverage(covered="reactions"))
    except Exception:
        log.exception("unparseable discord reaction clear, skipping")
        return None


def parse_discord_pin_message(
    message: Any, *, own_id: str, account_key: str,
) -> Observation | None:
    """Use the pin service message as evidence because it identifies the pinned message."""
    mtype = getattr(message, "type", None)
    mtype = getattr(mtype, "value", mtype)
    if message is None or mtype != 6 or getattr(message, "guild", None) is None:
        return None
    if str(getattr(message.author, "id", "")) == own_id:
        return None
    ref = getattr(message, "reference", None)
    target_id = getattr(ref, "message_id", None) if ref is not None else None
    if not target_id:
        return None                       # a pin notice naming nothing
    return Observation(
        object_kind="pin", scope=_message_scope(message, account_key),
        object_ref=f"pin_set:{message.channel.id}", operation="add",
        payload=PinPayload(message=EditTarget(message_id=str(target_id))),
        target=EditTarget(message_id=str(target_id)),
        actor_id=str(message.author.id), actor_status="known",
        occurred_ms=_timestamp_ms(message.id), time_quality="upstream")


def parse_discord_pins_update(
    channel: Any, last_pin: Any, *, account_key: str,
) -> Observation | None:
    """Mark the pin set incomplete because an update names neither target nor actor. An empty set
    never claims the pins emptied, and a thread's pins stay their own set."""
    guild = getattr(channel, "guild", None)
    if channel is None or guild is None:
        return None
    parent_id = getattr(channel, "parent_id", None)
    room_id = parent_id if parent_id is not None else channel.id
    return Observation(
        object_kind="pin",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=f"{guild.id}/{room_id}"),
        object_ref=f"pin_set:{channel.id}", operation="snapshot",
        payload=PinPayload(pins=()),
        actor_status="not_supplied", time_quality="unknown",
        coverage=Coverage(
            complete=False, covered="pin_set",
            gaps=("targets", "actor"),
            reason="CHANNEL_PINS_UPDATE names no message or actor"))


def parse_discord_message_metadata(
    message: Any, *, account_key: str,
) -> Observation | None:
    """Attach the forwarded message's origin to its own envelope. Without a resolvable reference
    the message stays a forwarded marker; no origin is fabricated."""
    snapshots = getattr(message, "message_snapshots", None) or ()
    if (message is None or not snapshots
            or getattr(message, "guild", None) is None):
        return None
    ref = getattr(message, "reference", None)
    ref_id = getattr(ref, "message_id", None) if ref is not None else None
    if not ref_id:
        return None
    origin = "discord:{}/{}".format(
        getattr(ref, "guild_id", None) or "",
        getattr(ref, "channel_id", None) or "",
    ).rstrip("/") + f"/{ref_id}"
    return Observation(
        object_kind="message_metadata",
        scope=_message_scope(message, account_key),
        object_ref=f"msg:{message.id}", operation="create",
        payload=MessageMetadataPayload(forward_origin=origin),
        target=EditTarget(message_id=str(message.id)),
        actor_id=str(message.author.id), actor_status="known",
        occurred_ms=_timestamp_ms(message.id), time_quality="upstream")


def parse_discord_thread_create(
    thread: Any, *, account_key: str,
) -> Observation | None:
    """`THREAD_CREATE` → `room/create` for the thread — the lifecycle event,
    not a roster read. `owner_id` is the creator (the `d.member.user_id`
    Discord also sends is the BOT'S join, a different fact)."""
    guild = getattr(thread, "guild", None)
    if thread is None or guild is None:
        return None
    owner = getattr(thread, "owner_id", None)
    fields: dict[str, Any] = {
        "name": getattr(thread, "name", None),
        "owner_id": str(owner) if owner is not None else None,
        "archived": getattr(thread, "archived", None),
        "locked": getattr(thread, "locked", None),
        "auto_archive_duration": getattr(thread, "auto_archive_duration", None),
        "rate_limit_per_user": getattr(thread, "slowmode_delay", None),
        "type": getattr(getattr(thread, "type", None), "value",
                        getattr(thread, "type", None)),
    }
    parent_id = getattr(thread, "parent_id", None)
    fields["parent_id"] = (
        str(parent_id) if parent_id is not None else None)
    return Observation(
        object_kind="room",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=f"{guild.id}/{parent_id or thread.id}"),
        object_ref=f"thread:{thread.id}", operation="create",
        payload=RoomPayload(
            fields={k: v for k, v in fields.items() if v is not None}),
        actor_id=str(owner) if owner is not None else "",
        actor_status="known" if owner is not None else "not_supplied",
        occurred_ms=_timestamp_ms(thread.id), time_quality="upstream")


def parse_discord_thread_update(
    data: Any, *, account_key: str,
) -> Observation | None:
    """Keep the after-state snapshot because Discord supplies no prior thread object for
    comparison."""
    try:
        guild_id = str(data.get("guild_id") or "")
        thread_id = str(data.get("id") or "")
        if not guild_id or not thread_id:
            return None
        meta = data.get("thread_metadata") or {}
        fields = {
            "name": data.get("name"),
            "parent_id": (str(data["parent_id"])
                          if data.get("parent_id") is not None else None),
            "archived": meta.get("archived"),
            "locked": meta.get("locked"),
            "auto_archive_duration": meta.get("auto_archive_duration"),
            "rate_limit_per_user": data.get("rate_limit_per_user"),
        }
        return Observation(
            object_kind="room",
            scope=SourceScope(
                platform="discord", account_key=account_key,
                conversation_id=(
                    f"{guild_id}/{data.get('parent_id') or thread_id}")),
            object_ref=f"thread:{thread_id}", operation="snapshot",
            payload=RoomPayload(
                fields={k: v for k, v in fields.items() if v is not None}),
            actor_status="not_supplied", time_quality="unknown",
            coverage=Coverage(covered="fields"))
    except Exception:
        log.exception("unparseable discord thread update, skipping")
        return None


def parse_discord_thread_delete(
    raw: Any, *, account_key: str,
) -> Observation | None:
    """`RawThreadDeleteEvent` → `room/withdraw`. The event names no actor —
    a deletion never invents one, and prior messages keep their thread tag."""
    try:
        guild_id = str(getattr(raw, "guild_id", "") or "")
        thread_id = str(getattr(raw, "thread_id", "") or "")
        if not guild_id or not thread_id:
            return None
        return Observation(
            object_kind="room",
            scope=SourceScope(
                platform="discord", account_key=account_key,
                conversation_id=(
                    f"{guild_id}/{getattr(raw, 'parent_id', None) or thread_id}")),
            object_ref=f"thread:{thread_id}", operation="withdraw",
            payload=RoomPayload(fields={}),
            actor_status="not_supplied", time_quality="unknown")
    except Exception:
        log.exception("unparseable discord thread delete, skipping")
        return None


def parse_discord_channel_update(
    channel: Any, *, account_key: str,
) -> Observation | None:
    """`guild_channel_update`'s AFTER channel → `room/snapshot` of the
    covered channel fields — the AFTER object, never a guessed delta."""
    guild = getattr(channel, "guild", None)
    if channel is None or guild is None:
        return None
    overwrites = {}
    for target, ow in (getattr(channel, "permission_overwrites", None)
                       or {}).items():
        try:
            allow, deny = ow.pair()
        except (AttributeError, TypeError, ValueError):
            continue
        overwrites[str(getattr(target, "id", target))] = {
            "allow": allow.value, "deny": deny.value}
    fields = {
        "name": getattr(channel, "name", None),
        "topic": getattr(channel, "topic", None),
        "position": getattr(channel, "position", None),
        "parent_id": (str(getattr(channel, "parent_id", None) or "")
                      or None),
        "nsfw": getattr(channel, "nsfw", None),
        "rate_limit_per_user": getattr(channel, "slowmode_delay", None),
        "type": getattr(getattr(channel, "type", None), "value",
                        getattr(channel, "type", None)),
        "permission_overwrites": overwrites,
    }
    return Observation(
        object_kind="room",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=f"{guild.id}/{channel.id}"),
        object_ref=f"channel:{channel.id}", operation="snapshot",
        payload=RoomPayload(
            fields={k: v for k, v in fields.items() if v is not None}),
        actor_status="not_supplied", time_quality="unknown",
        coverage=Coverage(covered="fields"))


def parse_discord_role_update(
    role: Any, *, account_key: str,
) -> Observation | None:
    """`guild_role_update`'s AFTER role → `room/snapshot` at GUILD scope —
    a role belongs to the guild, not to any one channel's room."""
    guild = getattr(role, "guild", None)
    if role is None or guild is None:
        return None
    permissions = getattr(getattr(role, "permissions", None), "value", None)
    color = getattr(getattr(role, "color", None), "value", None)
    fields = {
        "name": getattr(role, "name", None),
        "permissions": permissions,
        "position": getattr(role, "position", None),
        "color": color,
        "hoist": getattr(role, "hoist", None),
        "mentionable": getattr(role, "mentionable", None),
        "managed": getattr(role, "managed", None),
    }
    return Observation(
        object_kind="room",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=str(guild.id)),
        object_ref=f"role:{role.id}", operation="snapshot",
        payload=RoomPayload(
            fields={k: v for k, v in fields.items() if v is not None}),
        actor_status="not_supplied", time_quality="unknown",
        coverage=Coverage(covered="fields"))


def parse_discord_member_add(
    member: Any, *, account_key: str,
) -> Observation | None:
    """Scope joins to the guild's member collection because guild membership cannot establish
    channel audience."""
    guild = getattr(member, "guild", None)
    if member is None or guild is None:
        return None
    user_id = str(getattr(member, "id", "") or "")
    if not user_id:
        return None
    roles = ",".join(str(getattr(r, "id", r)) for r in
                     getattr(member, "roles", None) or ())
    joined = getattr(member, "joined_at", None)
    try:
        occurred = int(joined.timestamp() * 1000) if joined is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        occurred = None
    return Observation(
        object_kind="membership",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=str(guild.id)),
        object_ref=f"guild:{guild.id}", operation="add",
        payload=MembershipPayload(role=roles, state="member"),
        subject_ref=user_id,
        actor_status="not_supplied",
        occurred_ms=occurred,
        time_quality="upstream" if occurred is not None else "unknown")


def parse_discord_member_remove(
    raw: Any, *, account_key: str,
) -> Observation | None:
    """`RawMemberRemoveEvent` → `membership/remove` on the guild set. The
    event names no actor and a removal establishes no voluntary departure —
    `state="left"` records only that the member is gone."""
    try:
        guild_id = str(getattr(raw, "guild_id", "") or "")
        user = getattr(raw, "user", None)
        user_id = str(getattr(user, "id", "") or "")
        if not guild_id or not user_id:
            return None
        return Observation(
            object_kind="membership",
            scope=SourceScope(
                platform="discord", account_key=account_key,
                conversation_id=guild_id),
            object_ref=f"guild:{guild_id}", operation="remove",
            payload=MembershipPayload(state="left"),
            subject_ref=user_id,
            actor_status="not_supplied", time_quality="unknown")
    except Exception:
        log.exception("unparseable discord member remove, skipping")
        return None


def parse_discord_member_update(
    member: Any, *, account_key: str,
) -> Observation | None:
    """`guild_member_update`'s AFTER member → `membership/revise` of that
    subject's entry on the guild set (roles as reported)."""
    guild = getattr(member, "guild", None)
    if member is None or guild is None:
        return None
    user_id = str(getattr(member, "id", "") or "")
    if not user_id:
        return None
    roles = ",".join(str(getattr(r, "id", r)) for r in
                     getattr(member, "roles", None) or ())
    return Observation(
        object_kind="membership",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=str(guild.id)),
        object_ref=f"guild:{guild.id}", operation="revise",
        payload=MembershipPayload(role=roles, state="member"),
        subject_ref=user_id,
        actor_status="not_supplied", time_quality="unknown")


def _ev_ms(value: Any) -> int | None:
    """A scheduled-event datetime as epoch ms, or None."""
    try:
        return int(value.timestamp() * 1000) if value is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


_SCHEDULED_EVENT_FIELDS = (
    "name", "description", "entity_type", "status", "location_name",
    "channel_name",
)


def _scheduled_event_fields(
    ev: Any, *, source_user_count: int | None = None,
) -> dict[str, Any]:
    """Omit external join URLs and covers and report those gaps to the caller."""
    fields: dict[str, Any] = {}
    name = getattr(ev, "name", None)
    if isinstance(name, str) and name:
        fields["name"] = name
    desc = getattr(ev, "description", None)
    if isinstance(desc, str) and desc:
        fields["description"] = desc
    et = getattr(ev, "entity_type", None)
    et_name = getattr(et, "name", None) or (
        str(et) if et is not None else "")
    if et_name:
        fields["entity_type"] = et_name
    status = getattr(ev, "status", None)
    st_name = getattr(status, "name", None) or (
        str(status) if status is not None else "")
    if st_name:
        fields["status"] = st_name
    start = _ev_ms(getattr(ev, "start_time", None))
    if start is not None:
        fields["start_ms"] = start
    end = _ev_ms(getattr(ev, "end_time", None))
    if end is not None:
        fields["end_ms"] = end
    # discord.py flattens metadata, so read location directly; channel needs the guild cache.
    loc = getattr(ev, "location", None)
    if isinstance(loc, str) and loc:
        fields["location_name"] = loc
    try:
        channel = getattr(ev, "channel", None)
    except AttributeError:
        channel = None
    ch_name = getattr(channel, "name", None) if channel is not None else None
    if isinstance(ch_name, str) and ch_name:
        fields["channel_name"] = ch_name
    user_count = source_user_count
    if (isinstance(user_count, int) and not isinstance(user_count, bool)
            and user_count >= 0):
        fields["interested_count"] = user_count
    return fields


def parse_discord_scheduled_event(
    ev: Any, *, operation: Operation, account_key: str,
    source_user_count: int | None = None,
) -> Observation | None:
    """Record scheduled events at guild scope. A missing user count is unknown rather than zero.
    Withhold the URL and cover as coverage gaps."""
    # `guild_id` is the direct payload field — `ev.guild` is a CACHE property
    # that is None whenever the guild dropped out of cache, and dropping the
    # observation on it would silently lose live dispatches.
    guild_id = getattr(ev, "guild_id", None) if ev is not None else None
    ev_id = str(getattr(ev, "id", "") or "")
    if guild_id is None or not ev_id:
        return None
    object_ref = f"event:{ev_id}"
    gaps = ["join_url", "image"]
    if operation == "withdraw":
        metadata: dict[str, Any] = {"name": str(getattr(ev, "name", "") or "")}
    else:
        fields = _scheduled_event_fields(ev, source_user_count=source_user_count)
        entity_type = str(fields.pop("entity_type", "") or "")
        metadata = {
            "name": fields.pop("name", ""),
            "status": str(fields.pop("status", "") or ""),
            "entity_type": entity_type,
            "description": str(fields.pop("description", "") or ""),
            "location_name": str(fields.pop("location_name", "") or ""),
            "channel_name": str(fields.pop("channel_name", "") or ""),
        }
        if fields.get("start_ms") is not None:
            metadata["start_time_s"] = fields["start_ms"] // 1000
        if fields.get("end_ms") is not None:
            metadata["end_time_s"] = fields["end_ms"] // 1000
        if fields.get("interested_count") is not None:
            metadata["interested_count"] = fields["interested_count"]
        else:
            gaps.append("interested_count")
        if operation == "revise":
            # `after` is complete: a covered field it omits is cleared with an explicit None.
            metadata = {k: v for k, v in metadata.items() if v != ""}
            for key in ("name", "status", "entity_type", "description",
                        "location_name", "start_time_s", "end_time_s"):
                if key not in metadata:
                    metadata[key] = None
            # `channel` resolves through the guild cache: an uncached channel is UNKNOWN (a gap),
            # never a clear — only a declared `external` entity proves the event has no channel.
            if "channel_name" not in metadata:
                if entity_type == "external":
                    metadata["channel_name"] = None
                else:
                    gaps.append("channel_name")
        else:
            metadata = {k: v for k, v in metadata.items()
                        if v != "" and v is not None}
    return Observation(
        object_kind="artifact",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=str(guild_id)),
        object_ref=object_ref, operation=operation,
        payload=ArtifactPayload(
            artifact_kind="event", metadata=metadata, custody="declared"),
        actor_status="not_supplied", time_quality="unknown",
        coverage=Coverage(
            complete=False, covered="fields",
            gaps=tuple(gaps),
            reason="external join URL and cover withheld by policy"))


def parse_discord_scheduled_event_user(
    ev: Any, user: Any, *, added: bool, account_key: str,
) -> Observation | None:
    """Fold RSVP changes per responder so one person's update cannot replace the full response
    set."""
    guild_id = getattr(ev, "guild_id", None) if ev is not None else None
    ev_id = str(getattr(ev, "id", "") or "")
    user_id = str(getattr(user, "id", "") or "")
    if guild_id is None or not ev_id or not user_id:
        return None
    return Observation(
        object_kind="artifact",
        scope=SourceScope(
            platform="discord", account_key=account_key,
            conversation_id=str(guild_id)),
        object_ref=f"event:{ev_id}", operation="revise",
        payload=ArtifactPayload(
            artifact_kind="event",
            metadata={"response": "interested" if added else ""},
            custody="declared"),
        actor_id=user_id, actor_status="known",
        time_quality="unknown", coverage=Coverage(covered="response"))
