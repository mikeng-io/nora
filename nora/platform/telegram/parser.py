"""Turn one Bot API update into the shared typed message, or into why it was not captured.

Channels, business and guest messages are refused on their own fields, because Telegram can
give them an admitted chat's id. `from` is a stand-in when a chat speaks, so it is ignored.
Nora is addressed only through entities, whose offsets count UTF-16 code units."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from nora.domain.media import MediaRef, label_for, render_placeholder
from nora.domain.models import NormalizedMessage, Quote

PLATFORM = "telegram"

#: The update kinds the bridge asks Telegram for.
ALLOWED_UPDATES: tuple[str, ...] = ("message",)

#: Prefix of a sender id that names a chat, never a person. Telegram user ids are
#: positive integers, so this form cannot equal any person's `user_id`.
CHAT_SENDER_PREFIX = "chat:"

#: Why an update left no capture: refused like a denied room, or of a kind not captured.
PassReason = Literal[
    "channel", "channel_direct_messages", "business", "guest",
    "ephemeral", "unsent", "no_content", "update_kind", "malformed",
]
_REFUSED: frozenset[str] = frozenset({"channel", "channel_direct_messages", "business", "guest"})


@dataclass(frozen=True)
class Captured:
    update_id: int
    message: NormalizedMessage


@dataclass(frozen=True)
class Passed:
    """An update confirmed without capture. `refused` is a room or sender kind Nora never
    admits; `uncaptured` is content this bridge does not capture."""

    update_id: int
    reason: PassReason

    @property
    def outcome(self) -> Literal["refused", "uncaptured"]:
        return "refused" if self.reason in _REFUSED else "uncaptured"


@dataclass(frozen=True)
class BotSelf:
    """Who Nora is on Telegram, from `getMe`."""

    user_id: int
    usernames: frozenset[str]  # lowercased, without "@"
    username: str | None = None  # as people find her by


def utf16_slice(text: str, offset: int, length: int) -> str | None:
    """The entity's text, or None when its UTF-16 range does not fit the text."""
    units = text.encode("utf-16-le")
    start, end = offset * 2, (offset + length) * 2
    if offset < 0 or length <= 0 or end > len(units):
        return None
    try:
        return units[start:end].decode("utf-16-le")
    except UnicodeDecodeError:  # the range splits a surrogate pair
        return None


def _mentions(text: str, entities: Any, me: BotSelf) -> frozenset[str]:
    """Nora by her username or a command naming her, and users Telegram resolved; no one else."""
    found: set[str] = set()
    for entity in entities if isinstance(entities, list) else ():
        if not isinstance(entity, dict):
            continue
        kind = entity.get("type")
        if kind == "text_mention":
            user = entity.get("user")
            if isinstance(user, dict) and isinstance(user.get("id"), int):
                found.add(str(user["id"]))
            continue
        if kind not in ("mention", "bot_command"):
            continue
        offset, length = entity.get("offset"), entity.get("length")
        if not isinstance(offset, int) or not isinstance(length, int):
            continue
        piece = utf16_slice(text, offset, length)
        if piece is None:
            continue
        if kind == "mention":
            name = piece[1:] if piece.startswith("@") else ""
        else:
            _, at, name = piece.partition("@")
            if not at:
                continue
        if name and name.lower() in me.usernames:
            found.add(str(me.user_id))
    return frozenset(found)


def _sender(message: dict[str, Any]) -> tuple[str, str | None] | None:
    """The speaking account: a chat speaking is that chat, never Telegram's stand-in `from`."""
    chat = message.get("sender_chat")
    if isinstance(chat, dict):
        if not isinstance(chat.get("id"), int):
            return None
        return f"{CHAT_SENDER_PREFIX}{chat['id']}", chat.get("title") or None
    user = message.get("from")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        return None
    name = " ".join(str(p) for p in (user.get("first_name"), user.get("last_name")) if p)
    return str(user["id"]), name or None


def _quote(message: dict[str, Any]) -> Quote | None:
    """The answered message; a forum topic's creation notice is the topic, not an answer."""
    replied = message.get("reply_to_message")
    if not isinstance(replied, dict) or "forum_topic_created" in replied:
        return None
    who = _sender(replied)
    if who is None:
        return None
    date = replied.get("date")
    return Quote(author_id=who[0],
                 text=str(replied.get("text") or replied.get("caption") or ""),
                 quoted_ts=date * 1000 if isinstance(date, int) else 0)


def _ref(item: Any, default_type: str, **flags: Any) -> MediaRef | None:
    if not isinstance(item, dict) or not isinstance(item.get("file_unique_id"), str):
        return None
    return MediaRef(platform_id=item["file_unique_id"],
                    media_type=str(item.get("mime_type") or default_type),
                    filename=item.get("file_name") or None,
                    size=item.get("file_size") if isinstance(item.get("file_size"), int) else None,
                    **flags)


def _media(message: dict[str, Any]) -> tuple[MediaRef, ...]:
    """What was sent, held by nobody; a live photo's photo and an animation's document once."""
    refs: list[MediaRef | None] = []
    photo = message.get("photo")
    if "live_photo" in message:
        refs.append(_ref(message["live_photo"], "video/mp4"))
    elif isinstance(photo, list) and photo:
        refs.append(_ref(photo[-1], "image/jpeg"))
    if "animation" in message:
        refs.append(_ref(message["animation"], "video/mp4"))
    elif "document" in message:
        refs.append(_ref(message["document"], "application/octet-stream"))
    refs.append(_ref(message.get("video"), "video/mp4"))
    refs.append(_ref(message.get("video_note"), "video/mp4"))
    refs.append(_ref(message.get("audio"), "audio/mpeg"))
    refs.append(_ref(message.get("voice"), "audio/ogg", voice_note=True))
    refs.append(_ref(message.get("sticker"), "image/webp", sticker=True))
    return tuple(r for r in refs if r is not None)


def _typed(message: dict[str, Any]) -> bool:
    """Whether a person typed the text: no caption, bot or chat, and nothing passed on."""
    user = message.get("from")
    return (bool(str(message.get("text") or "").strip())
            and isinstance(user, dict) and user.get("is_bot") is False
            and not any(key in message for key in (
                "forward_origin", "is_automatic_forward", "sender_chat", "via_bot"))
            # Words that carry a link do not show its address, which may be a file's.
            and all(part.get("type") != "text_link" for part in message.get("entities") or ()))


def _refusal(message: dict[str, Any]) -> PassReason | None:
    chat = message.get("chat")
    if not isinstance(chat, dict) or not isinstance(chat.get("id"), int):
        return "malformed"
    if message.get("business_connection_id"):
        return "business"
    if message.get("guest_query_id"):
        return "guest"
    if chat.get("is_direct_messages"):
        return "channel_direct_messages"
    if chat.get("type") not in ("private", "group", "supergroup"):
        return "channel"
    if message.get("receiver_user") is not None or message.get("ephemeral_message_id"):
        return "ephemeral"
    if not isinstance(message.get("message_id"), int) or message["message_id"] <= 0:
        return "unsent"
    return None


_UPDATE_REFUSALS: dict[str, PassReason] = {
    "channel_post": "channel", "edited_channel_post": "channel",
    "business_message": "business", "edited_business_message": "business",
    "guest_message": "guest",
}


def parse_update(update: Any, me: BotSelf) -> Captured | Passed:
    if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
        return Passed(-1, "malformed")
    uid = update["update_id"]
    message = update.get("message")
    if not isinstance(message, dict):
        kind = next((k for k in update if k != "update_id"), "")
        return Passed(uid, _UPDATE_REFUSALS.get(kind, "update_kind"))
    reason = _refusal(message)
    if reason is not None:
        return Passed(uid, reason)
    sender = _sender(message)
    if sender is None:
        return Passed(uid, "malformed")
    chat = message["chat"]
    has_text = isinstance(message.get("text"), str)
    raw_text = message.get("text") if has_text else message.get("caption")
    text: str = raw_text if isinstance(raw_text, str) else ""
    entities = message.get("entities" if has_text else "caption_entities")
    media = _media(message)
    # A member passing on somebody's words did not write them, or call her by them. A
    # channel's own post copied into its discussion group is the channel speaking.
    forwarded = "forward_origin" in message and not message.get("is_automatic_forward")
    parts = [text.strip()] if text.strip() else []
    parts += [render_placeholder(label_for(ref)) for ref in media]
    if not parts:
        return Passed(uid, "no_content")
    if forwarded:
        parts.insert(0, "[forwarded message]")
    date = message.get("date")
    return Captured(uid, NormalizedMessage(
        platform=PLATFORM,
        conversation_id=str(chat["id"]),
        conversation_type="dm" if chat.get("type") == "private" else "group",
        sender_id=sender[0],
        sender_name=sender[1],
        timestamp=date * 1000 if isinstance(date, int) else 0,
        body=" ".join(parts),
        raw=message,
        mentions=frozenset() if forwarded else _mentions(text, entities, me),
        quote=_quote(message),
        media=media,
        by_bot="sender_chat" not in message and message.get("from", {}).get("is_bot") is True,
        typed_words=_typed(message),
        message_id=str(message["message_id"]),
        thread=(str(message["message_thread_id"])
                if message.get("is_topic_message")
                and isinstance(message.get("message_thread_id"), int) else ""),
    ))
