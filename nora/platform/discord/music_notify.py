"""Resolve announcements from current policy so validated changes apply mid-session. Keep slash
replies in the invoking channel because the requester is waiting there. Nothing here may raise:
the manager awaits Notify unguarded inside its transitions."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar

import discord

from nora.platform.discord.channels import placement_of
from nora.platform.discord.command_acts import DiscordCommandActs

log = logging.getLogger("nora.music")
_NOTICE_ID: ContextVar[str] = ContextVar("music_notice_id", default="")


@contextmanager
def notice_event(identity: str):
    token = _NOTICE_ID.set(identity)
    try:
        yield
    finally:
        _NOTICE_ID.reset(token)

#: A Discord snowflake is a 64-bit id, so 17-20 decimal digits in practice.
#: The bound is a sanity check on a hand-copied value, not a parser.
_SNOWFLAKE_MIN_DIGITS = 17
_SNOWFLAKE_MAX_DIGITS = 20

# None means no guild channel is configured. A callable, not the Policy, so the platform layer
# never imports nora.policy.
ResolveMusicChannel = Callable[[str], str | None]

#: Answers "the live Discord client, right now" — `DiscordAdapter.
#: current_client`. A GETTER and never a captured client: see `make_notify`.
ClientGetter = Callable[[], "discord.Client | None"]


def no_music_channel(_guild_id: str) -> None:
    """Fall back to the session's starting channel when no destination is configured."""
    return None


def is_snowflake(value: str) -> bool:
    """Require plausible ASCII decimal IDs because isdigit accepts non-ASCII forms. Length limits
    also reject zero and oversized integers that cannot name channels."""
    return (
        value.isascii()
        and value.isdecimal()
        and _SNOWFLAKE_MIN_DIGITS <= len(value) <= _SNOWFLAKE_MAX_DIGITS
    )


def make_notify(
    *,
    client: Callable[[], discord.Client | None],
    guild_id: str,
    fallback_channel_id: str | None,
    resolve_music_channel: ResolveMusicChannel = no_music_channel,
    command_acts: DiscordCommandActs | None = None,
):
    """Look up the live client per announcement because sessions can span reconnects; pass the
    adapter's getter, never a lambda over a captured client. The start channel stays the fallback
    when no music channel is set or it stops resolving."""

    async def notify(text: str) -> None:
        try:
            await _post(text)
        except Exception:
            # Contain routing and client lookup errors as well as send failures.
            log.exception(
                "music notify: announcement for guild %s failed and was dropped "
                "(text: %r)", guild_id, text,
            )

    async def _post(text: str) -> None:
        live = _live_client(client)
        if live is None:
            log.warning(
                "music notify: no usable Discord client for guild %s — "
                "announcement dropped (text: %r)", guild_id, text,
            )
            return
        routed = resolve_music_channel(guild_id)
        channel = _messageable(live, routed, guild_id) if routed is not None else None
        if routed is not None and channel is None:
            # Fall back when the configured channel disappears, loses access or belongs to another
            # guild.
            log.warning(
                "music notify: guild %s routes to channel %s (policy.toml "
                "music_channel) but it is not usable — falling back to %s",
                guild_id, routed, fallback_channel_id,
            )
        fallback = _messageable(live, fallback_channel_id, guild_id)
        if channel is None:
            channel = fallback
        if channel is None:
            log.warning(
                "music notify: guild %s has no usable channel "
                "(routed=%s, fallback=%s) — announcement dropped (text: %r)",
                guild_id, routed, fallback_channel_id, text,
            )
            return
        if await send(channel, text, ordinal=0) != _REFUSED:
            # Sent, or UNKNOWN (a 5xx / dropped connection): the message may
            # already be in the channel, and posting it to a second channel
            # would duplicate it. Only a definite refusal falls back.
            return
        # A visible channel can refuse writes. Retry elsewhere only on definite refusal.
        if fallback is not None and fallback is not channel:
            log.warning(
                "music notify: guild %s could not post to channel %s — "
                "retrying the session's own channel %s",
                guild_id, routed, fallback_channel_id,
            )
            await send(fallback, text, ordinal=1)

    async def send(channel, text: str, *, ordinal: int) -> str:
        if command_acts is None:
            return await _send(channel, text, guild_id)
        origin = f"{guild_id}/{fallback_channel_id}" if fallback_channel_id else None
        return await command_acts.notice(
            channel, lambda: _send(channel, text, guild_id), room=origin,
            ordinal=ordinal, event=_NOTICE_ID.get(),
        )

    return notify


_SENT = "sent"
#: Discord definitely did not post it (403 missing permission, 404 channel gone).
_REFUSED = "refused"
#: The send raised but the message may have landed (5xx, dropped connection).
_UNKNOWN = "unknown"


async def _send(channel: discord.abc.Messageable, text: str, guild_id: str) -> str:
    """Send silently to avoid repeated alerts and retry only definite refusals."""
    try:
        await channel.send(text, silent=True)
    except (discord.Forbidden, discord.NotFound) as exc:
        log.warning(
            "music notify: send to channel %s refused for guild %s: %s",
            getattr(channel, "id", "?"), guild_id, exc,
        )
        return _REFUSED
    except discord.HTTPException as exc:
        log.warning(
            "music notify: send to channel %s failed for guild %s (outcome unknown, "
            "not retrying elsewhere): %s",
            getattr(channel, "id", "?"), guild_id, exc,
        )
        return _UNKNOWN
    log.info(
        "music notify: sent %r to channel %s (guild %s)",
        text, getattr(channel, "id", "?"), guild_id,
    )
    return _SENT


def _live_client(get: Callable[[], discord.Client | None]) -> discord.Client | None:
    """Return None for absent or closed clients because channel caches survive disconnects."""
    live = get()
    if live is None or live.is_closed():
        return None
    return live


def _messageable(
    client: discord.Client, channel_id: str | None, guild_id: str,
) -> discord.abc.Messageable | None:
    """Check guild because Discord searches across guilds. None means unusable here."""
    if channel_id is None or not is_snowflake(channel_id):
        return None
    channel = client.get_channel(int(channel_id))
    if not isinstance(channel, discord.abc.Messageable) or getattr(
            placement_of(channel), "refused", None) is not None:
        return None   # nothing is ever posted into a private thread
    guild = getattr(channel, "guild", None)
    if guild is None or str(guild.id) != guild_id:
        log.warning(
            "music notify: channel %s is not in guild %s (guild=%s) — refusing "
            "to post one guild's announcements outside it",
            channel_id, guild_id, getattr(guild, "id", None),
        )
        return None
    return channel
