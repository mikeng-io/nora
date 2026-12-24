"""What stands before the words of a graph row where a model reads it, and taking it off again.

The renderer writes the header with these words. A model that copies a row into a note of its own
copies the header too, and there it is no part of what the note says."""

from __future__ import annotations

import re
from typing import Final

PRIVATE_ORIGIN: Final = "From a private conversation"
DO_NOT_SHARE: Final = "Do not share"
READ_ONLY: Final = "(read-only)"
ROLES: Final = ("subject", "author", "participant", "owner", "owed_to")
#: How a claim was come to, by its reasoning.
HOW: Final = {"told": "reported", "induced": "inferred from observations", "deduced": "inferred"}
INFERRED: Final = "inferred"
_PARTS = ("fact", "trait", "guess", "situation", "lesson", "skill", "grade", "sighting", "claim")
_STATES = ("Superseded", "Retired", "Ended", "Hidden", "Disputed", "Awaiting_weighing")


def role_words(role: str, identity: str | None) -> str:
    return f"{role.replace('_', ' ').capitalize()} {identity or 'unknown'}"


def room_words(handle: str) -> str:
    return f"Room {handle}"


def claim_words(part: str | None, how: str | None, confidence: str | None) -> str:
    """The kind of a claim, and `how` it was come to where it was inferred."""
    said = (part or "claim").capitalize()
    if how is None:
        return said
    return f"{said}, {how}" + (f" with {confidence} confidence" if confidence else "")


def _any(words: tuple[str, ...] | list[str]) -> str:
    return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))


_END = r"[.。]\s*"
_HANDLE = re.compile(rf"\[[^\[\]\s]{{1,120}}\](?: {re.escape(READ_ONLY)})?\s+")
#: Words that open a header: nothing else a note says begins with one of these sentences.
_SURE = re.compile("(?:" + "|".join((
    re.escape(PRIVATE_ORIGIN) + _END, re.escape(DO_NOT_SHARE) + _END,
    re.escape(room_words("room:")) + r"[0-9a-f]{12}" + _END,
    rf"(?:{_any([part.capitalize() for part in _PARTS])}), "
    rf"(?:{_any([*HOW.values(), INFERRED])})(?: with \w+ confidence)?" + _END,
)) + ")")
#: Words that could begin a sentence of the note's own, so they go only after one of those above.
_THEN = re.compile("(?:" + "|".join((
    rf"(?:{_any([role_words(role, '').removesuffix('unknown') for role in ROLES])})\S+?" + _END,
    rf"(?:{_any([part.capitalize() for part in _PARTS])})" + _END,
    rf"(?:{_any(list(_STATES))})" + _END,
)) + ")")


def without_row_header(text: str) -> str:
    """A note without a header copied to its start. One that holds nothing else is left alone."""
    rest, sure = text.lstrip(), False
    if handle := _HANDLE.match(rest):
        behind = rest[handle.end():]
        if _SURE.match(behind):
            rest, sure = behind, True
    while piece := _SURE.match(rest) or (_THEN.match(rest) if sure else None):
        rest, sure = rest[piece.end():], True
    return rest if sure and rest.strip() else text
