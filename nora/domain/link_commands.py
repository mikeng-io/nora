"""The two private messages of a first account. Code alone reads them, from any account."""

from __future__ import annotations

from typing import Literal

from nora.domain.models import NormalizedMessage

LinkCommand = Literal["link", "unlink"]
_COMMANDS: dict[str, LinkCommand] = {"!!!link": "link", "!!!unlink": "unlink"}


def link_command(message: NormalizedMessage) -> LinkCommand | None:
    """The command a private message is, whole: one that says or brings anything else is none."""
    if (message.conversation_type != "dm" or message.media or message.quote is not None
            or message.edit_of is not None or message.touch is not None):
        return None
    return _COMMANDS.get(message.body.strip().lower())
