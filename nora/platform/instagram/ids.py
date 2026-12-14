"""Normalize Instagram wire identifiers while preserving the distinction between public and
messaging IDs."""

from __future__ import annotations

# THREAD ranges represent everyone and carry the chat ID in the fbid field.
THREAD_RANGE_TYPE = "THREAD"

#: The range type a mention of an actual account carries. Anything else is
#: refused by `is_person_mention` — fail-closed, because the whole cost of
#: getting this wrong is a room id sitting in a set that resolves people.
PROFILE_RANGE_TYPE = "PROFILE"


def fbid_form(value: object) -> str:
    """Normalize messaging IDs consistently across senders, quotes, mentions and self aliases.
    Invalid IDs become an empty string that matches nobody."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def igid_form(value: object) -> str:
    """Keep public Instagram identity separate even where its numeric normalization matches
    messaging IDs."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def conversation_id_for(room_id: object) -> str:
    """Preserve the short thread ID verbatim because policy uses exact string matching."""
    if not isinstance(room_id, str):
        return ""
    return room_id.strip()


def is_person_mention(range_type: object) -> bool:
    """Exclude THREAD ranges because their fbid belongs to the chat rather than a person."""
    if range_type is None or range_type == "":
        return True
    return range_type == PROFILE_RANGE_TYPE
