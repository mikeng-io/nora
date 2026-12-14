"""Splice composer-resolved UTF-16 ranges first because Discord needs inline IDs. Use guild names
only for mentions, never for disclosure decisions. Leave ambiguous names and failed reads as plain
text because a wrong ping is worse than no ping."""

from __future__ import annotations

import logging

import aiohttp

from ...domain.ports import Mention
from ...domain.utf16 import utf16_index

log = logging.getLogger("nora.discord.mention_resolve")

DEFAULT_API_BASE = "https://discord.com/api/v10"

# Match the roster's single-page ceiling for the same guild endpoint. A partial list is safe here,
# unlike for disclosure: a missed member's name just stays unresolved.
MAX_MEMBERS_PER_PAGE = 1000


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


async def fetch_named_members(
    token: str, *, base_url: str, guild_id: str, client_timeout: aiohttp.ClientTimeout,
) -> dict[str, str]:
    """`{display_name: snowflake_id}` for one guild. Never raises — `{}` on
    any failure, mirroring `DiscordRoster.roster`'s contract: the caller is
    mid-send, and a wedged lookup must degrade the send, not take it down."""
    headers = {"Authorization": f"Bot {token}"}
    try:
        async with (
            aiohttp.ClientSession(timeout=client_timeout) as session,
            session.get(
                f"{base_url}/guilds/{guild_id}/members",
                headers=headers,
                params={"limit": str(MAX_MEMBERS_PER_PAGE)},
            ) as resp,
        ):
            if resp.status != 200:
                log.warning(
                    "member read for guild %s returned HTTP %s; mentions unresolved",
                    guild_id, resp.status,
                )
                return {}
            body = await resp.json()
    except Exception:
        log.warning(
            "member read for guild %s failed; mentions unresolved", guild_id, exc_info=True,
        )
        return {}
    if not isinstance(body, list):
        log.warning("member read for guild %s returned a non-list body", guild_id)
        return {}

    by_name: dict[str, list[str]] = {}
    for entry in body:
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
