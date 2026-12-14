"""Turn mentions into Discord `<@id>` pings: pure functions over caller-supplied data.
`splice_composed_mentions` writes the ids the composer already resolved at their UTF-16 spans.
`resolve_outbound_mentions` is the fallback for an `@Name` no composed mention covered, matched
against `named_member_ids` over the guild's member rows; names serve mentions, never disclosure.
It never guesses: a display name two members share is dropped, an unknown name stays plain text.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from ...domain.ports import Mention
from ...domain.utf16 import utf16_index

log = logging.getLogger("nora.discord.mention_resolve")


def member_names(entry: object) -> tuple[str, ...]:
    """Prefer guild nickname, then global name and username to match Discord display precedence."""
    if not isinstance(entry, dict):
        return ()
    user = entry.get("user")
    if not isinstance(user, dict):
        return ()
    return tuple(name for name in (entry.get("nick"), user.get("global_name"), user.get("username"))
                 if isinstance(name, str) and name)


def _member_id(entry: dict) -> str | None:
    user = entry.get("user")
    user_id = user.get("id") if isinstance(user, dict) else None
    return user_id if isinstance(user_id, str) and user_id else None


def named_member_ids(rows: Iterable[object]) -> dict[str, str]:
    """`{display_name: snowflake_id}` for one guild's member rows. A name two
    members share is dropped, never guessed."""
    by_name: dict[str, list[str]] = {}
    for entry in rows:
        name = next(iter(member_names(entry)), None)
        member_id = _member_id(entry) if isinstance(entry, dict) else None
        if name is None or member_id is None:
            continue
        by_name.setdefault(name, []).append(member_id)

    resolved: dict[str, str] = {}
    for name, ids in by_name.items():
        if len(ids) == 1:
            resolved[name] = ids[0]
        else:
            log.warning(
                "%d guild members share the display name %r; skipping — an "
                "ambiguous mention is never guessed", len(ids), name,
            )
    return resolved


def resolve_outbound_mentions(
    text: str, named_members: dict[str, str],
) -> tuple[str, tuple[str, ...]]:
    """Resolve longest names first so shorter prefixes cannot steal a mention. Permit pings only for
    IDs actually spliced."""
    if not named_members or "@" not in text:
        return text, ()
    spliced: list[str] = []
    for name in sorted(named_members, key=len, reverse=True):
        token = f"@{name}"
        if token in text:
            text = text.replace(token, f"<@{named_members[name]}>")
            spliced.append(named_members[name])
    return text, tuple(spliced)


def splice_composed_mentions(
    text: str, mentions: tuple[Mention, ...],
) -> tuple[str, tuple[str, ...]]:
    """Convert UTF-16 units to Python indices and splice right to left because each replacement
    shifts later positions."""
    if not mentions:
        return text, ()
    ordered = sorted(range(len(mentions)), key=lambda i: mentions[i].start, reverse=True)
    for i in ordered:
        mention = mentions[i]
        start = utf16_index(text, mention.start)
        end = utf16_index(text, mention.start + mention.length)
        text = text[:start] + f"<@{mention.recipient}>" + text[end:]
    return text, tuple(m.recipient for m in mentions)
