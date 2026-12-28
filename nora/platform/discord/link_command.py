"""The two commands of a first account in a private chat: `docs/design/identity/linking.md`."""

from __future__ import annotations

import logging

from ...domain.link_commands import link_command
from ...domain.models import NormalizedMessage
from .parser import _DiscordMessage, _media_ref, _quoted, _timestamp_ms

log = logging.getLogger(__name__)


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
