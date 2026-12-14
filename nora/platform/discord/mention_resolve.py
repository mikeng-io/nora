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


def _member_name(entry: object) -> str | None:
    """`nick` > `global_name` > `username`, discord.py's `Member.display_name` order."""
    if not isinstance(entry, dict):
        return None
    user = entry.get("user")
    if not isinstance(user, dict):
        return None
    nick = entry.get("nick")
    name = nick or user.get("global_name") or user.get("username")
    return name if isinstance(name, str) and name else None


def _member_id(entry: dict) -> str | None:
    user = entry.get("user")
    user_id = user.get("id") if isinstance(user, dict) else None
    return user_id if isinstance(user_id, str) and user_id else None


def named_member_ids(rows: Iterable[object]) -> dict[str, str]:
    """`{display_name: snowflake_id}` for one guild's member rows. A name two
    members share is dropped, never guessed."""
    by_name: dict[str, list[str]] = {}
    for entry in rows:
        name = _member_name(entry)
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
    """Replace `@<a known display name>` in `text` with a real `<@id>` ping.

    Longest name first, so `@Miles Novak` resolves whole rather than matching the
    shorter `@Miles` and leaving ` Novak` dangling as plain text. Only names this
    guild's member list actually has are spliced — an unrecognized `@Someone`
    is left exactly as the model wrote it.

    Returns the (possibly rewritten) text and the ids actually spliced — the
    only ids the caller may tell Discord it's allowed to ping
    (`allowed_mentions.users`).
    """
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
    """Splice `<@id>` over every `Mention` the composer already resolved.

    `Mention.start`/`.length` are UTF-16 code units (`nora.agent.outbound`'s
    contract — the same one Signal's `bodyRange` uses), computed once, upstream
    of this call, against `identity.toml` and THIS room's live roster
    (`OutboundComposer._recipient`). There is nothing left to resolve here:
    the only job is converting a unit Python `str` slicing does not use into
    one it does (`nora.domain.utf16.utf16_index`) and writing the id in.

    **Right-to-left, sorted by `start` descending.** Every splice changes the
    length of `text` — `<@100000000000000002>` is not the same UTF-16 length
    as `@Tyler Cortez`, and it does not have to be — so splicing the LEFTMOST
    mention first would shift the Python string index of every mention still
    to come. Splicing the last one first never touches a byte an earlier
    mention's offset depends on.

    Returns the (rewritten) text and the ids spliced, in the same order
    `mentions` arrived in — the only ids the caller may tell Discord it's
    allowed to ping (`allowed_mentions.users`).
    """
    if not mentions:
        return text, ()
    ordered = sorted(range(len(mentions)), key=lambda i: mentions[i].start, reverse=True)
    for i in ordered:
        mention = mentions[i]
        start = utf16_index(text, mention.start)
        end = utf16_index(text, mention.start + mention.length)
        text = text[:start] + f"<@{mention.recipient}>" + text[end:]
    return text, tuple(m.recipient for m in mentions)
