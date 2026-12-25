"""Expose music controls as Discord slash commands."""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import math
from collections.abc import Callable, Coroutine, Iterator
from typing import Any

import discord
from discord import app_commands

from nora.infra.voice.http_controller import (
    VoiceControllerError,
    VoiceControllerRefused,
    VoiceControllerUnavailable,
    VoiceControllerUncertain,
)
from nora.infra.voice.hub import VoiceControllerHub
from nora.platform.discord import music_messages as m
from nora.platform.discord.channels import is_voice_channel
from nora.platform.discord.command_acts import DiscordCommandActs, command_event
from nora.platform.discord.discord_commands import DiscordCommands
from nora.platform.discord.music_manager import Connect, MusicPlayerManager
from nora.platform.discord.music_notify import (
    ClientGetter,
    ResolveMusicChannel,
    make_notify,
    no_music_channel,
)
from nora.platform.discord.music_player import PlayerStatus, PlayOutcome, VoiceSession
from nora.platform.discord.music_watch import PeopleIn
from nora.platform.discord.voice_gate import voice_join_decision

log = logging.getLogger("nora.music")

# `/music queue` pages through the queue (`_QueuePaginator`, below): one message
# listing every track would blow past Discord's 2000-char cap (HTTPException
# 50035) on a long queue, which playlist expansion makes routine.
_QUEUE_PAGE_SIZE = 10
_QUEUE_VIEW_TIMEOUT_SECONDS = 180.0


def _notify_factory(
    interaction: discord.Interaction,
    guild_id: str,
    *,
    client: ClientGetter,
    resolve_music_channel: ResolveMusicChannel,
    command_acts: DiscordCommandActs | None = None,
):
    """Resolve the live client per post because sessions outlive Gateway connections."""
    return make_notify(
        client=client,
        guild_id=guild_id,
        fallback_channel_id=(
            str(interaction.channel_id) if interaction.channel_id else None
        ),
        resolve_music_channel=resolve_music_channel,
        command_acts=command_acts,
    )


def _connect_factory(hub: VoiceControllerHub | None, guild_id: str, channel_id: str) -> Connect:
    """Build only for a caller in voice; without a hub the join fails closed as unavailable."""

    async def connect() -> VoiceSession:
        if hub is None:
            raise VoiceControllerUnavailable(
                "no audio-controller configured for this guild ([speech.tts] sidecars)"
            )
        return await hub.join(guild_id, channel_id)

    return connect


def _requester_voice_channel(interaction: discord.Interaction) -> discord.VoiceChannel | None:
    member = interaction.user
    if not isinstance(member, discord.Member) or member.voice is None:
        return None
    channel = member.voice.channel
    return channel if isinstance(channel, discord.VoiceChannel) else None


def _who(interaction: discord.Interaction) -> str:
    return f"{interaction.user}({interaction.user.id})"


def _reply_for(outcome: PlayOutcome) -> str:
    """Select wording from the shared outcome table."""
    if outcome.status == "nothing_found" or outcome.track is None:
        return m.nothing_found_line()
    if outcome.status == "playing":
        return m.now_playing_line(outcome.track)
    return m.queued_line(outcome.track, outcome.queued_count)


class _QueuePaginator(discord.ui.View):
    """Refresh live queue status on each click because playback can change between pages."""

    def __init__(
        self, manager: MusicPlayerManager, guild_id: str,
        command_acts: DiscordCommandActs | None = None,
        origin: discord.Interaction | None = None,
    ) -> None:
        super().__init__(timeout=_QUEUE_VIEW_TIMEOUT_SECONDS)
        self._manager = manager
        self._guild_id = guild_id
        self._command_acts = command_acts or DiscordCommandActs()
        self._origin = origin
        self._page = 0
        self.message: discord.Message | None = None

    def render_page(self, status: PlayerStatus) -> str:
        """Caller's job to have already checked `now_playing is not None`
        -- that's what makes it worth showing a queue reply at all."""
        now_playing = status.now_playing
        if now_playing is None:
            return m.nothing_playing_line()
        pages = max(1, math.ceil(len(status.queue) / _QUEUE_PAGE_SIZE))
        self._page = max(0, min(self._page, pages - 1))
        start = self._page * _QUEUE_PAGE_SIZE
        page_tracks = status.queue[start : start + _QUEUE_PAGE_SIZE]
        lines = [m.now_playing_line(now_playing, paused=status.paused)]
        if status.queue:
            lines.append(f"Queue (page {self._page + 1}/{pages}):")
            lines += [f"{start + i + 1}. {t.title}" for i, t in enumerate(page_tracks)]
        self.previous_page.disabled = self._page <= 0
        self.next_page.disabled = self._page >= pages - 1
        return "\n".join(lines)

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.secondary)
    async def previous_page(
        self, interaction: discord.Interaction, _button: discord.ui.Button,
    ) -> None:
        self._page -= 1
        await self._refresh_page(interaction)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def next_page(
        self, interaction: discord.Interaction, _button: discord.ui.Button,
    ) -> None:
        self._page += 1
        await self._refresh_page(interaction)

    async def _refresh_page(self, interaction: discord.Interaction) -> None:
        status = await self._manager.status(self._guild_id)
        if status is None or status.now_playing is None:
            for child in self.children:
                child.disabled = True  # type: ignore[attr-defined]
            await self._command_acts.respond(
                interaction, "edit", content="Nothing is playing.", view=self
            )
            self.stop()
            return
        await self._command_acts.respond(
            interaction, "edit", content=self.render_page(status), view=self
        )

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True  # type: ignore[attr-defined]
        if self.message is not None:
            with contextlib.suppress(discord.HTTPException):
                await self._command_acts.timeout(self.message, self._origin, self)


class MusicCommands(app_commands.Group):
    """Keep command registration scoped to one connection attempt."""

    def __init__(
        self,
        manager: MusicPlayerManager,
        *,
        hub: VoiceControllerHub | None = None,
        voice_guild_ids: frozenset[str] = frozenset(),
        resolve_music_channel: ResolveMusicChannel = no_music_channel,
        client: ClientGetter | None = None,
        command_acts: DiscordCommandActs | None = None,
    ) -> None:
        super().__init__(name="music", description="Play music in a voice channel.")
        self._manager = manager
        self._hub = hub
        self._voice_guild_ids = voice_guild_ids
        self._resolve_music_channel = resolve_music_channel
        # Production uses the current adapter client because a captured interaction can outlive its
        # connection.
        self._client = client
        self._command_acts = command_acts or DiscordCommandActs()

    @app_commands.command(
        name="play", description="Play a track, or queue it if one's already playing.",
    )
    @app_commands.describe(query="A YouTube URL, or search text")
    @command_event
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        if interaction.guild_id is None:
            await self._command_acts.respond(interaction, "reply",
                m.music_not_in_server_line(), ephemeral=True,
            )
            return
        guild_id = str(interaction.guild_id)
        log.info(
            "music command: /music play guild=%s user=%s query=%r",
            guild_id, _who(interaction), query,
        )
        channel = _requester_voice_channel(interaction)
        # Restrict new joins to the caller's allowed channel. Reusing a live session needs no join.
        decision = voice_join_decision(
            is_member=isinstance(interaction.user, discord.Member),
            guild_id=guild_id,
            caller_channel_id=str(channel.id) if channel is not None else None,
            allowed_guilds=self._voice_guild_ids,
        )
        if decision != "ok" and await self._manager.status(guild_id) is None:
            line = (
                m.join_voice_channel_line()
                if decision == "not_in_voice"
                else m.not_in_allowed_guild_line()
            )
            log.info(
                "music command: /music play guild=%s -> rejected (%s)", guild_id, decision,
            )
            await self._command_acts.respond(interaction, "reply", line, ephemeral=True)
            return
        connect = (
            _connect_factory(self._hub, guild_id, str(channel.id))
            if channel is not None and decision == "ok" else None
        )

        notify_channel_id = str(interaction.channel_id) if interaction.channel_id else None
        voice_channel_id = (
            str(channel.id) if connect is not None and channel is not None else None
        )
        await self._command_acts.respond(interaction, "defer")
        try:
            outcome = await self._manager.play(
                guild_id=guild_id, query_or_url=query, requested_by=str(interaction.user.id),
                added_at=discord.utils.utcnow(), connect=connect,
                notify=_notify_factory(
                    interaction, guild_id,
                    client=self._client or (lambda: interaction.client),
                    resolve_music_channel=self._resolve_music_channel,
                    command_acts=self._command_acts,
                ),
                voice_channel_id=voice_channel_id,
                notify_channel_id=notify_channel_id,
            )
        except VoiceControllerUncertain:
            log.warning("music play for guild %s has no known end", guild_id)
            await self._command_acts.respond(interaction, "followup",
                m.controller_unavailable_line(), ephemeral=True, silent=True,
            )
            return
        except Exception:
            # Resolve deferred interactions even when controller connection raises.
            log.exception("music play failed for guild %s", guild_id)
            await self._command_acts.respond(interaction, "followup",
                m.join_failed_line(), ephemeral=True, silent=True,
            )
            return
        if outcome is None:
            log.info(
                "music command: /music play guild=%s -> rejected (not in a voice channel)",
                guild_id,
            )
            await self._command_acts.respond(interaction, "followup",
                m.join_voice_channel_line(), ephemeral=True, silent=True,
            )
            return
        log.info("music command: /music play guild=%s -> %s", guild_id, outcome.status)
        if outcome.status == "nothing_found":
            await self._command_acts.respond(
                interaction, "followup", _reply_for(outcome), silent=True
            )
            return
        # No control view: music is driven by asking Nora, or by the slash
        # commands below, and nothing else. One reply, no components.
        await self._command_acts.respond(interaction, "followup", _reply_for(outcome), silent=True)

    @app_commands.command(name="skip", description="Skip the current track.")
    @command_event
    async def skip(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return
        guild_id = str(interaction.guild_id)
        log.info("music command: /music skip guild=%s user=%s", guild_id, _who(interaction))
        await self._command_acts.respond(interaction, "defer")
        try:
            skipped = await self._manager.skip(guild_id)
        except VoiceControllerError:
            # Report controller failure so a deferred skip cannot hang unanswered.
            log.exception("music skip failed for guild %s", guild_id)
            await self._command_acts.respond(
                interaction, "followup", m.controller_unavailable_line(), silent=True
            )
            return
        if skipped is None:
            await self._command_acts.respond(
                interaction, "followup", m.nothing_playing_line(), silent=True
            )
            return
        await self._command_acts.respond(
            interaction, "followup", m.skipped_line(skipped), silent=True
        )

    @app_commands.command(
        name="top", description="Move a queued track to play next.",
    )
    @app_commands.describe(position="The queue position shown by /music queue (1 = plays next)")
    async def top(
        self, interaction: discord.Interaction, position: app_commands.Range[int, 1, 500],
    ) -> None:
        if interaction.guild_id is None:
            return
        guild_id = str(interaction.guild_id)
        log.info(
            "music command: /music top guild=%s user=%s position=%s",
            guild_id, _who(interaction), position,
        )
        await self._command_acts.respond(interaction, "defer")
        moved = await self._manager.top(guild_id, position)
        if moved is None:
            await self._command_acts.respond(
                interaction, "followup", m.nothing_queued_at_position_line(), silent=True
            )
            return
        await self._command_acts.respond(interaction, "followup", m.next_line(moved), silent=True)

    @app_commands.command(name="queue", description="Show what's playing and queued.")
    @command_event
    async def queue(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return
        await self._command_acts.respond(interaction, "defer")
        guild_id = str(interaction.guild_id)
        status = await self._manager.status(guild_id)
        if status is None or status.now_playing is None:
            await self._command_acts.respond(
                interaction, "followup", m.nothing_playing_line(), silent=True
            )
            return
        view = _QueuePaginator(self._manager, guild_id, self._command_acts, interaction)
        content = view.render_page(status)
        if len(status.queue) <= _QUEUE_PAGE_SIZE:
            # Fits on one screen -- no buttons that would only ever sit
            # disabled.
            await self._command_acts.respond(interaction, "followup", content, silent=True)
            return
        await self._command_acts.respond(interaction, "followup", content, view=view, silent=True)
        view.message = await interaction.original_response()

    @app_commands.command(name="pause", description="Pause playback.")
    @command_event
    async def pause(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return
        guild_id = str(interaction.guild_id)
        log.info("music command: /music pause guild=%s user=%s", guild_id, _who(interaction))
        await self._command_acts.respond(interaction, "defer")
        try:
            ok = await self._manager.pause(guild_id)
        except VoiceControllerRefused:
            # Speech holds the connection (controller's `pause_during_speech`)
            # — a refusal, not a crash.
            await self._command_acts.respond(
                interaction, "followup", m.cannot_pause_now_line(), silent=True
            )
            return
        except VoiceControllerError:
            log.exception("music pause failed for guild %s", guild_id)
            await self._command_acts.respond(
                interaction, "followup", m.controller_unavailable_line(), silent=True
            )
            return
        await self._command_acts.respond(interaction, "followup",
            m.paused_line() if ok else m.nothing_playing_line(), silent=True,
        )

    @app_commands.command(name="resume", description="Resume playback.")
    @command_event
    async def resume(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return
        guild_id = str(interaction.guild_id)
        log.info("music command: /music resume guild=%s user=%s", guild_id, _who(interaction))
        await self._command_acts.respond(interaction, "defer")
        try:
            ok = await self._manager.resume(guild_id)
        except VoiceControllerRefused:
            await self._command_acts.respond(
                interaction, "followup", m.cannot_pause_now_line(), silent=True
            )
            return
        except VoiceControllerError:
            log.exception("music resume failed for guild %s", guild_id)
            await self._command_acts.respond(
                interaction, "followup", m.controller_unavailable_line(), silent=True
            )
            return
        await self._command_acts.respond(interaction, "followup",
            m.resumed_line() if ok else m.not_paused_line(), silent=True,
        )

    @app_commands.command(name="stop", description="Stop playback and clear the queue.")
    @command_event
    async def stop(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            return
        guild_id = str(interaction.guild_id)
        log.info("music command: /music stop guild=%s user=%s", guild_id, _who(interaction))
        await self._command_acts.respond(interaction, "defer")
        try:
            await self._manager.stop(guild_id)
        except VoiceControllerError:
            # `MusicPlayer.stop` deletes the persisted row before
            # this can be raised (a controller outage), so the session is
            # already gone even though the reply below reports the outage.
            log.exception("music stop failed for guild %s", guild_id)
            await self._command_acts.respond(
                interaction, "followup", m.controller_unavailable_line(), silent=True
            )
            return
        await self._command_acts.respond(interaction, "followup", m.stopped_line(), silent=True)

    @app_commands.command(name="volume", description="Set playback volume (0-200%).")
    @app_commands.describe(percent="Volume as a percentage, 0-200 (100 = normal)")
    @command_event
    async def volume(
        self, interaction: discord.Interaction, percent: app_commands.Range[int, 0, 200],
    ) -> None:
        if interaction.guild_id is None:
            return
        guild_id = str(interaction.guild_id)
        log.info(
            "music command: /music volume guild=%s user=%s percent=%s",
            guild_id, _who(interaction), percent,
        )
        await self._command_acts.respond(interaction, "defer")
        # Discord checks 0-200 percent before the manager verifies its 0-2 multiplier.
        try:
            result = await self._manager.set_volume(guild_id, percent / 100.0)
        except VoiceControllerError:
            log.exception("music volume failed for guild %s", guild_id)
            await self._command_acts.respond(
                interaction, "followup", m.controller_unavailable_line(), silent=True
            )
            return
        if result is None:
            await self._command_acts.respond(
                interaction, "followup", m.nothing_playing_line(), silent=True
            )
            return
        if not result:
            await self._command_acts.respond(
                interaction, "followup", m.volume_out_of_range_line(), silent=True
            )
            return
        await self._command_acts.respond(
            interaction, "followup", m.volume_line(percent), silent=True
        )


async def register(
    client: discord.Client,
    manager: MusicPlayerManager,
    *,
    hub: VoiceControllerHub | None = None,
    voice_guild_ids: frozenset[str] = frozenset(),
    resolve_music_channel: ResolveMusicChannel = no_music_channel,
    client_getter: ClientGetter | None = None,
    admission: Callable[
        [discord.Interaction], Coroutine[Any, Any, bool]] | None = None,
    command_acts: DiscordCommandActs | None = None,
) -> None:
    """Sync commands per attempt because reconnects create fresh clients. None leaves discord.py's
    default admission open to all. No empty-channel handler: the controller reports it itself."""
    tree = app_commands.CommandTree(client)
    if admission is not None:
        # The tree's documented global-check seam — an instance assignment,
        # so typeshed reads it as writing over a method.
        tree.interaction_check = admission  # type: ignore[method-assign]
    tree.add_command(MusicCommands(
        manager, hub=hub, voice_guild_ids=voice_guild_ids,
        resolve_music_channel=resolve_music_channel,
        client=client_getter,
        command_acts=command_acts,
    ))
    tree.add_command(
        DiscordCommands(
            hub=hub, voice_guild_ids=voice_guild_ids, manager=manager, command_acts=command_acts,
        )
    )
    try:
        await (command_acts or DiscordCommandActs()).sync(
            tree, getattr(getattr(client, "ws", None), "session_id", None) or "",
            str(getattr(client, "application_id", "") or ""),
        )
    except discord.HTTPException as exc:
        # The commands Discord already has go on working; music and voice still have to come back.
        log.error("discord command sync refused: %s", exc)


@contextlib.contextmanager
def ready_step(name: str) -> Iterator[None]:
    """One step of what follows when Discord is there: it fails alone, and the next ones go on."""
    try:
        yield
    except Exception:
        log.exception("discord is ready, and one step of the start failed: %s", name)


def _anybody_in(channel: Any) -> bool:
    return any(not member.bot for member in channel.members)


def people_in_voice(client_getter: ClientGetter) -> PeopleIn:
    """Whether a voice channel has anybody but bots in it, None when that cannot be told."""
    def _people_in(channel_id: str) -> bool | None:
        client = client_getter()
        channel = None if client is None else client.get_channel(int(channel_id))
        return _anybody_in(channel) if is_voice_channel(channel) else None

    return _people_in


async def resume_persisted_sessions(
    client: discord.Client,
    manager: MusicPlayerManager,
    *,
    hub: VoiceControllerHub | None,
    resolve_music_channel: ResolveMusicChannel = no_music_channel,
    client_getter: ClientGetter | None = None,
    command_acts: DiscordCommandActs | None = None,
) -> None:
    """Resume only with a human present to avoid playing into an empty room. Adopt a surviving
    controller connection. Repeated ready events are safe because the manager skips live players."""
    for session in await manager.persisted_sessions():
        held = None if hub is None else await hub.found(session.guild_id)
        if held is not None and held.room is not None:
            # The controller has kept her where she was, also when somebody moved her there.
            session = dataclasses.replace(session, voice_channel_id=held.room)
        channel = client.get_channel(int(session.voice_channel_id))
        if channel is None:
            try:
                channel = await client.fetch_channel(int(session.voice_channel_id))
            except discord.HTTPException:
                channel = None
        if not is_voice_channel(channel) or not _anybody_in(channel):
            log.info(
                "not resuming music session for guild %s (channel gone or empty)",
                session.guild_id,
            )
            await manager.discard_persisted_session(session.guild_id)
            continue

        try:
            await manager.resume_persisted_session(
                session,
                connect=_connect_factory(hub, session.guild_id, session.voice_channel_id),
                # Read current policy first on resume because routing may have changed during
                # downtime. Use the persisted destination only as fallback.
                notify=make_notify(
                    # The adapter's getter, not the `on_ready` client this
                    # scan is running under — see `_notify_factory` for what a
                    # captured, later-closed client costs.
                    client=client_getter or (lambda: client),
                    guild_id=session.guild_id,
                    fallback_channel_id=session.notify_channel_id,
                    command_acts=command_acts,
                    resolve_music_channel=resolve_music_channel,
                ),
            )
        except Exception:
            log.exception("failed to resume music session for guild %s", session.guild_id)
