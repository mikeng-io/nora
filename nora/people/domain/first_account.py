"""What a person and their private chat see while a first account is claimed."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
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


_DOTS = "····-····-····"
_NO_NAME = "somebody who manages me and gave no name"
_NEVER_GIVE = ("Type it in the web app only if that is you, and never give it to anybody, whoever "
               "asks. It works for {lifetime}. If you did not ask for it, do nothing.")


def offer_text(offers: Sequence[OfferedCode], lifetime: str, *, hidden: bool = False) -> str:
    """What the chat is answered. `hidden`: as it is recorded, without the codes."""
    said = [(_DOTS if hidden else offer.code, offer.whose or _NO_NAME) for offer in offers]
    if len(said) == 1:
        [(code, whose)] = said
        head = f"{code} adds this chat to a sign-in with me: that of {whose}."
    else:
        head = ("Several people are adding their first chat. Each code adds this one to one "
                "sign-in with me:\n"
                + "\n".join(f"{code}: that of {whose}" for code, whose in said))
    return f"{head}\n\n{_NEVER_GIVE.format(lifetime=lifetime)}"


CLAIMED_TEXT = ("This chat is now yours with me: it belongs to the sign-in that you typed the code "
                "in. If that was not you, or you want it undone, send !!!unlink here.")
UNDONE_TEXT = ("Undone: this chat belongs to no sign-in with me any more, and every session of "
               "that sign-in has ended.")
NOT_UNDONE_TEXT = "I could not undo it just now, so nothing changed. Send !!!unlink again soon."


def told_managers_text(whose: str | None, platform: str, digits: str | None) -> str:
    """What the others who manage are told. The chat's own name is left out: a stranger wrote it."""
    ending = f" ending in {digits}" if digits else ""
    return (f"{whose or 'Somebody who manages me'} added a first chat account to their sign-in "
            f"with me: {platform}{ending}. If that should not be, look at who manages me in the "
            "web app.")
