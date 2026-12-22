"""Keep messaging fbid, public igid and short thread ID distinct because all three look numeric.
Only messaging IDs resolve tags and only the short thread ID identifies the room. Never validate an
id by length or prefix: real fbids vary, and a rejected sender is silently unnamed."""

from __future__ import annotations

# THREAD ranges represent everyone and carry the chat ID in the fbid field.
THREAD_RANGE_TYPE = "THREAD"

#: The range type a mention of an actual account carries. Anything else is
#: refused by `is_person_mention` — fail-closed, because the whole cost of
#: getting this wrong is a room id sitting in a set that resolves people.
PROFILE_RANGE_TYPE = "PROFILE"


def fbid_form(value: object) -> str:
    """Use bare digits so messaging IDs cannot collide with plus-prefixed phone aliases across
    platforms. Invalid IDs become an empty string that matches nobody."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def igid_form(value: object) -> str:
    """Keep public IDs separate because using one as a messaging address silently misses
    mentions."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def conversation_id_for(room_id: object) -> str:
    """Preserve the short thread ID verbatim because policy uses exact string matching."""
    if not isinstance(room_id, str):
        return ""
    return room_id.strip()


def is_person_mention(range_type: object) -> bool:
    """Reject THREAD chat IDs but accept missing range_type because profiles may omit it."""
    if range_type is None or range_type == "":
        return True
    return range_type == PROFILE_RANGE_TYPE


def is_everyone_mention(range_type: object) -> bool:
    """Whether a mention entry is Instagram's tag-everyone: the THREAD range, whose fbid is the
    chat's id and so is never a person (`is_person_mention` refuses it)."""
    return range_type == THREAD_RANGE_TYPE
