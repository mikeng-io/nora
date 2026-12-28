"""Let discord.py own reconnects. Observe resumed as well as ready because routine reconnects resume
without a fresh identify and would otherwise leave health stuck offline."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from discord import ConnectionClosed, LoginFailure

log = logging.getLogger("nora.discord.listener")

#: What the gateway closes a connection with when it does not take the token.
_NOT_AUTHENTICATED = 4004


def token_refused(exc: Exception) -> bool:
    """Whether Discord refused the bot's token, which no later try mends."""
    return isinstance(exc, LoginFailure) or (
        isinstance(exc, ConnectionClosed) and exc.code == _NOT_AUTHENTICATED)


class _ClientLike(Protocol):
    # Use Any to accommodate the SDK's generic event decorator signature.
    def event(self, coro: Any, /) -> Any: ...

    async def start(self, token: str) -> None: ...


class DiscordListener:
    def __init__(
        self,
        client: _ClientLike,
        token: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_ready_extra: Callable[[], Awaitable[None]] | None = None,
        on_resumed_extra: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._client = client
        self._token = token
        self._clock = clock
        # Register on ready only because resume keeps the commands from the same client's initial
        # identification.
        self._on_ready_extra = on_ready_extra
        # `on_resumed` is the edge a missed event hides behind — the
        # onboarding reconciler marks its collections dirty here.
        self._on_resumed_extra = on_resumed_extra
        self.connected = False
        self.last_event_at: float | None = None
        self.outage_guilds: set[str] = set()
        #: Roles that were deleted: whoever had one is still held with its id.
        self.gone_roles: set[int] = set()

    async def on_guild_unavailable(self, guild: Any) -> None:
        """Mark the guild's held members stale: discord.py keeps it cached and
        `chunked`, and on recovery merges members without clearing departures.
        Only a full `on_ready` reloads members and clears `outage_guilds`."""
        self.outage_guilds.add(str(guild.id))
        log.warning("discord guild %s unavailable; its member list is stale", guild.id)

    async def on_guild_role_delete(self, role: Any) -> None:
        self.gone_roles.add(role.id)

    async def listen(
        self,
        on_message_cb: Callable[[Any], Awaitable[None]],
        on_edit_cb: Callable[[Any], Awaitable[None]] | None = None,
        on_touch_cb: Callable[[str, Any], Awaitable[None]] | None = None,
        on_observation_cb: Callable[[str, Any], Awaitable[None]] | None = None,
    ) -> None:
        """Use raw edits because cached callbacks miss older messages and reconnects. discord.py 2.4
        and later include the full message in the raw payload."""
        async def on_ready() -> None:
            self.connected, self.outage_guilds, self.gone_roles = True, set(), set()  # all reloaded
            # Count connection edges because after restart quiet channels may have no message to
            # start the liveness series.
            self.last_event_at = self._clock()
            log.info("discord gateway connected")
            if self._on_ready_extra is not None:
                await self._on_ready_extra()

        async def on_resumed() -> None:
            # Mark resume as connected because it restores a session without another ready event.
            self.connected = True
            self.last_event_at = self._clock()   # a connected edge — see `on_ready`
            log.info("discord gateway resumed")
            if self._on_resumed_extra is not None:
                await self._on_resumed_extra()

        async def on_message(message: Any) -> None:
            self.last_event_at = self._clock()
            try:
                await on_message_cb(message)
            except Exception as exc:  # noqa: BLE001 — SDK-dispatch boundary; logged by type, never swallowed
                log.error("event handler raised; continuing: %s", type(exc).__name__)

        async def on_raw_message_edit(payload: Any) -> None:
            self.last_event_at = self._clock()
            if on_edit_cb is None:
                return
            try:
                await on_edit_cb(payload.message)
            except Exception as exc:  # noqa: BLE001 — SDK-dispatch boundary; logged by type
                log.error("edit handler raised; continuing: %s", type(exc).__name__)

        # REACTIONS and DELETES, raw for `on_raw_message_edit`'s reason: the cached events miss any
        # message older than the cache. `on_touch_cb` receives the event's
        # name and its raw payload; the adapter parses it.
        async def _touch(kind: str, payload: Any) -> None:
            self.last_event_at = self._clock()
            if on_touch_cb is None:
                return
            try:
                await on_touch_cb(kind, payload)
            except Exception as exc:  # noqa: BLE001 — SDK-dispatch boundary; logged by type
                log.error("%s handler raised; continuing: %s", kind, type(exc).__name__)

        async def on_raw_reaction_add(payload: Any) -> None:
            await _touch("reaction_add", payload)

        async def on_raw_reaction_remove(payload: Any) -> None:
            await _touch("reaction_remove", payload)

        async def on_raw_message_delete(payload: Any) -> None:
            await _touch("delete", payload)

        # Prefer raw observations to avoid relying on the message cache. Keep them out of message
        # callbacks.
        async def _observation(kind: str, payload: Any) -> None:
            self.last_event_at = self._clock()
            if on_observation_cb is None:
                return
            try:
                await on_observation_cb(kind, payload)
            except Exception as exc:  # noqa: BLE001 — SDK-dispatch boundary; logged by type
                log.error("%s handler raised; continuing: %s", kind, type(exc).__name__)

        async def on_raw_poll_vote_add(payload: Any) -> None:
            await _observation("poll_vote_add", payload)

        async def on_raw_poll_vote_remove(payload: Any) -> None:
            await _observation("poll_vote_remove", payload)

        async def on_raw_reaction_clear(payload: Any) -> None:
            await _observation("reaction_clear_all", payload)

        async def on_raw_reaction_clear_emoji(payload: Any) -> None:
            await _observation("reaction_clear_emoji", payload)

        async def on_guild_channel_pins_update(channel: Any, last_pin: Any) -> None:
            await _observation("pins_update", (channel, last_pin))

        async def on_thread_create(thread: Any) -> None:
            await _observation("thread_create", thread)

        async def on_raw_thread_update(raw: Any) -> None:
            await _observation("thread_update", raw)

        async def on_raw_thread_delete(raw: Any) -> None:
            await _observation("thread_delete", raw)

        async def on_member_join(member: Any) -> None:
            await _observation("member_join", member)

        async def on_raw_member_remove(raw: Any) -> None:
            await _observation("member_remove", raw)

        async def on_member_update(before: Any, after: Any) -> None:
            await _observation("member_update", (before, after))

        async def on_guild_channel_update(before: Any, after: Any) -> None:
            await _observation("channel_update", (before, after))

        async def on_guild_role_update(before: Any, after: Any) -> None:
            await _observation("role_update", (before, after))

        # Guild scheduled events — a guild-scoped object, never a channel's
        # audience; the observation bind keeps that grain.
        async def on_scheduled_event_create(scheduled_event: Any) -> None:
            await _observation("scheduled_event_create", scheduled_event)

        async def on_scheduled_event_update(before: Any, after: Any) -> None:
            await _observation("scheduled_event_update", (before, after))

        async def on_scheduled_event_delete(scheduled_event: Any) -> None:
            await _observation("scheduled_event_delete", scheduled_event)

        async def on_scheduled_event_user_add(scheduled_event: Any, user: Any) -> None:
            await _observation("scheduled_event_user_add", (scheduled_event, user))

        async def on_scheduled_event_user_remove(scheduled_event: Any, user: Any) -> None:
            await _observation("scheduled_event_user_remove", (scheduled_event, user))

        async def on_disconnect() -> None:
            self.connected = False
            log.warning("discord gateway disconnected")

        # Registration binds on `coro.__name__` (discord.py's own convention),
        # which is exactly what the closures above are named for.
        for coro in (
            on_ready, on_resumed, on_message, on_raw_message_edit,
            on_raw_reaction_add, on_raw_reaction_remove, on_raw_message_delete,
            on_raw_poll_vote_add, on_raw_poll_vote_remove, on_raw_reaction_clear,
            on_raw_reaction_clear_emoji, on_guild_channel_pins_update,
            on_thread_create, on_raw_thread_update, on_raw_thread_delete,
            on_member_join, on_raw_member_remove, on_member_update,
            on_guild_channel_update, on_guild_role_update, self.on_guild_role_delete,
            on_scheduled_event_create, on_scheduled_event_update,
            on_scheduled_event_delete, on_scheduled_event_user_add,
            on_scheduled_event_user_remove, on_disconnect, self.on_guild_unavailable,
        ):
            self._client.event(coro)
        await self._client.start(self._token)
