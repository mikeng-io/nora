"""What a person and their private chat see while a first account is claimed."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from nora.domain.identity import Identifier
from nora.people.domain.links import _names_an_account, shown_account

#: A chat's own name is somebody else's text, so no more of it is shown than names somebody.
_NAME_LENGTH = 64


@dataclass(frozen=True)
class ClaimedFrom:
    """Whose chat a code came from, for the person who typed it to recognise as their own."""

    platform: str
    #: The chat's word for itself, which anybody may choose: `digits` cannot be chosen.
    name: str | None
    digits: str | None


@dataclass(frozen=True)
class OfferedCode:
    """A code to give in the chat that asked, for one of the people who wait."""

    code: str = field(repr=False)
    #: Whose sign-in it adds the chat to; empty where they gave no name.
    whose: str
    until: datetime


def plain_name(name: str | None) -> str | None:
    """`name` on one line, without what is not seen, or None when nothing is left."""
    seen = "".join(
        " " if char.isspace() else char for char in name or ""
        if char.isspace() or not unicodedata.category(char).startswith("C"))
    return " ".join(seen.split())[:_NAME_LENGTH].strip() or None


def claimed_from(
    platform: str, name: str | None, identifiers: Iterable[Identifier],
) -> ClaimedFrom:
    """Both the name and the digits, so that a borrowed name does not pass for the person's own."""
    held = tuple(identifiers)
    if name is not None and _names_an_account(name, held):
        name = None
    digits = shown_account(platform, None, held).label
    return ClaimedFrom(platform, name, None if digits is None else digits.lstrip("…"))
