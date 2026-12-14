"""`DiscordRoster` — who is in one Discord room, over the REST members list.

`nora.domain.ports.RosterSource`'s Discord implementation, mirroring
`nora.platform.signal.roster.SignalRoster`'s contract exactly: it selects ONE
conversation by id and it NEVER RAISES. The caller is a room-scoped tool
running inside a live turn, so an unreachable API has to become
`Roster(available=False)` — "I could not look" — and never an empty room,
which would read as "there is nobody here" (R-5, and `Roster`'s own docstring).

WHY THE GUILD'S MEMBERS, NOT THE CHANNEL'S. Discord has no "who is in this
channel" endpoint; channel access is computed from role and per-channel
permission overwrites, which would mean reading every role and every overwrite
and re-implementing Discord's permission resolution to get an answer it does
not itself expose. `GET /guilds/{id}/members` is the real, readable set.

That over-reports for a restricted channel — the roster may name people who
cannot actually see this room. For the disclosure invariant that is the SAFE
direction and not merely an acceptable one: R-21/R-31 ask whether the room's
people are a SUBSET of a Life360 circle, so a LARGER reported room can only
ever make `where_is` refuse where it might otherwise have spoken. It can never
cause a disclosure that a true channel roster would have blocked. The reverse
error — under-reporting, then disclosing to somebody the roster forgot — is the
one that would be unsafe, and this cannot make it.

REQUIRES THE GUILD_MEMBERS PRIVILEGED INTENT, toggled on for the application in
the Discord Developer Portal. Without it this endpoint answers 403 and every
room-scoped tool degrades to `unavailable` rather than guessing — the honest
failure, and one an operator can act on from the log line.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import aiohttp

from ...domain.ports import Roster

if TYPE_CHECKING:
    from .listener import DiscordListener

log = logging.getLogger("nora.discord.roster")

DEFAULT_API_BASE = "https://discord.com/api/v10"

# Matches `SignalRoster`'s budget and for its reason: two failed reads still fit
# inside a single model round trip, which is the unit a wedged dependency has to
# stay cheap relative to.
DEFAULT_TIMEOUT_SECONDS = 4.0

# The provider's maximum page size; a full page requires another read.
MAX_MEMBERS_PER_PAGE = 1000


def _member_ids(body: object) -> list[str] | None:
    if not isinstance(body, list) or len(body) > MAX_MEMBERS_PER_PAGE:
        return None
    ids = []
    for entry in body:
        user = entry.get("user") if isinstance(entry, dict) else None
        value = user.get("id") if isinstance(user, dict) else None
        if not isinstance(value, str) or not value.isascii() or not value.isdigit():
            return None
        ids.append(value)
    return ids


def _guild_half(conversation_id: str) -> str | None:
    """The guild id of `"<guild_id>/<channel_id>"` (policy.example.toml)."""
    guild_id, _, channel_id = conversation_id.partition("/")
    if channel_id:
        return guild_id
    # Unavailable, not empty: a malformed id is a wiring fault, and
    # answering "nobody is here" would hide it.
    log.warning(
        "conversation_id %r is not '<guild_id>/<channel_id>'; roster unavailable",
        conversation_id,
    )
    return None


def held_members(
    client: Any, listener: DiscordListener | None, guild_id: str,
) -> list[Any] | None:
    """The guild's held `discord.Member`s, or `None` unless connected, available, chunked,
    non-empty and with no outage since the last full ready: a held list missing
    someone under-reports, the unsafe direction (module docstring)."""
    if client is None or listener is None or not listener.connected:
        return None
    if not (guild_id.isascii() and guild_id.isdigit()):
        log.warning("guild_id %r is not a snowflake; member read refused", guild_id)
        return None
    if guild_id in listener.outage_guilds:
        return None
    guild = client.get_guild(int(guild_id))
    if guild is None or guild.unavailable or not guild.chunked:
        return None
    return list(guild.members) or None


def held_member_rows(
    client: Any, listener: DiscordListener | None, guild_id: str,
) -> list[dict] | None:
    """`held_members` in the REST member-row shape its readers parse:
    discovery reads `user.id`/`bot`/`system`, mention resolution reads
    `nick`/`global_name`/`username`."""
    members = held_members(client, listener, guild_id)
    if members is None:
        return None
    return [
        {"nick": m.nick,
         "user": {"id": str(m.id), "username": m.name, "global_name": m.global_name,
                  "bot": bool(m.bot), "system": bool(m.system)}}
        for m in members
    ]


def held_roster(client: Any, listener: DiscordListener | None, conversation_id: str) -> Roster:
    """`RosterSource.roster` over the held list: the guild of `conversation_id`."""
    guild_id = _guild_half(conversation_id)
    members = None if guild_id is None else held_members(client, listener, guild_id)
    if members is None:
        return Roster(available=False)
    return Roster(available=True, members=tuple(frozenset({str(m.id)}) for m in members))


class DiscordRoster:
    """Satisfies `nora.domain.ports.RosterSource` for Discord."""

    platform = "discord"

    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_API_BASE,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def roster(self, *, conversation_id: str) -> Roster:
        """The members of the guild `conversation_id` belongs to.

        `conversation_id` is `"<guild_id>/<channel_id>"` (policy.example.toml).
        The guild half is what identifies the member list; the channel half is
        not addressable here — see the module docstring.
        """
        guild_id = _guild_half(conversation_id)
        if guild_id is None:
            return Roster(available=False)

        rows = await self.guild_members(guild_id)
        if rows is None:
            return Roster(available=False)
        return Roster(
            available=True,
            members=tuple(frozenset({row["user"]["id"]}) for row in rows),
        )

    async def guild_members(self, guild_id: str) -> list[dict] | None:
        """The guild's raw member rows — `roster`'s read minus the id
        projection, for callers that need the provider fields the `Roster`
        shape drops (`user.bot`/`user.system` classify the account; the
        members list is the guild's, never a channel's audience). `None` on
        any read failure under exactly `roster`'s rules — a partial page
        set is never an answer.
        """
        if not (guild_id.isascii() and guild_id.isdigit()):
            log.warning("guild_id %r is not a snowflake; member read refused", guild_id)
            return None

        headers = {"Authorization": f"Bot {self._token}"}
        rows: list[dict] = []
        after = 0
        try:
            async with (
                asyncio.timeout(self._timeout.total),
                aiohttp.ClientSession(timeout=self._timeout) as session,
            ):
                while True:
                    params = {"limit": str(MAX_MEMBERS_PER_PAGE)}
                    if after:
                        params["after"] = str(after)
                    async with session.get(
                        f"{self._base_url}/guilds/{int(guild_id)}/members",
                        headers=headers, params=params, allow_redirects=False,
                    ) as resp:
                        if resp.status == 403:
                            log.error(
                                "roster read forbidden for guild %s — the GUILD_MEMBERS "
                                "privileged intent is probably off for this application; "
                                "room-scoped tools stay unavailable until it is enabled",
                                guild_id,
                            )
                            return None
                        if resp.status != 200:
                            log.warning("roster read returned HTTP %s", resp.status)
                            return None
                        body = await resp.json()
                        ids = _member_ids(body)
                    if ids is None:
                        log.error("roster read has malformed member rows; refusing partial roster")
                        return None
                    numeric = [int(value) for value in ids]
                    if len(set(numeric)) != len(numeric) or any(i <= after for i in numeric):
                        log.error(
                            "roster pagination repeated or regressed; refusing partial roster"
                        )
                        return None
                    rows.extend(body)
                    if len(ids) < MAX_MEMBERS_PER_PAGE:
                        return rows
                    after = max(numeric)
        except (TimeoutError, aiohttp.ClientError, ValueError, TypeError):
            # The total timeout covers ALL pages. A failed later page cannot
            # turn the already read prefix into a complete disclosure roster.
            log.warning("roster read failed; refusing partial roster")
            return None
