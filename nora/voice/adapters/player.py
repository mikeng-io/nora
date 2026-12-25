"""The player and the voice of the process that owns a server's voice connection, as the `voice`
contract asks for them (docs/design/api/contracts.md «Sound»): Nora's requests go to the one music
manager and to the controller, and what a controller reports moves the player on, once."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Scope,
    ScopeKind,
)
from nora.domain.music import QueuedTrack
from nora.domain.operation_records import Effect, Ended, OperationRecords
from nora.domain.ports import MusicToolBridge, MusicToolOutcome
from nora.infra.operation_records import FileOperationRecords
from nora.infra.voice.http_controller import EARLIER_RUN, VoiceControllerRefused
from nora.infra.voice.hub import Spoken, VoiceControllerHub
from nora.memory import ActAuthority, act_event
from nora.platform.discord.music_manager import MusicPlayerManager
from nora.platform.discord.music_messages import MUSIC_REASONS
from nora.voice.adapters.contract import (
    MAX_SOUND_BYTES,
    Add,
    Clear,
    GoPast,
    Pause,
    PlaybackEvent,
    PlayerListItem,
    PutNext,
    Resume,
    Say,
    SetVolume,
    SongItem,
    event_operations,
    lists_route,
    player_operations,
)
from nora.web.v1 import CollectionRoute, OperationRoute, RoomRef

log = logging.getLogger("nora.voice.player")

#: Longer than a controller keeps an event it could not hand over, or a caller sends one again.
KEEP = timedelta(days=7)
_FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 1.0, 60.0
_NO_CONNECTION = Ended(OperationOutcome.REJECTED, "no_such_connection")
_NOTHING_PLAYING = Ended(OperationOutcome.REJECTED, "nothing_playing")
_NOT_ADMITTED = Ended(OperationOutcome.DENIED, "room_not_admitted")
_NOTES = {line: reason for reason, line in MUSIC_REASONS.items()}


def _song(track: QueuedTrack | None) -> SongItem | None:
    return None if track is None else SongItem(title=track.title, address=track.url)


def _told(outcome: MusicToolOutcome) -> Ended:
    """The end of an operation, from what the player's own surface says of it."""
    if outcome.status == "ok":
        song = (None if outcome.title is None or outcome.url is None
                else {"title": outcome.title, "address": outcome.url})
        return Ended(OperationOutcome.COMPLETE, said={"song": song, "waits": outcome.queued})
    reason = None if outcome.uncertain else _NOTES.get(outcome.note)
    return Ended(OperationOutcome.UNCERTAIN if reason is None else OperationOutcome.REJECTED,
                 reason)


class VoiceEvents:
    """What a controller reports, applied to the player under its own checks: an event of an
    earlier connection or of another playback changes nothing."""

    def __init__(self, manager: MusicPlayerManager | None, hub: VoiceControllerHub) -> None:
        self._manager, self._hub = manager, hub

    async def effect(self, request: OperationRequest) -> Ended:
        """Apply one event, however long the way to the queue's store is broken: nobody else would
        move the player on. The controller is told `pending` meanwhile."""
        event: PlaybackEvent = request.payload
        if event.subject not in self._hub.guild_ids:
            return _NO_CONNECTION
        pause = _FIRST_PAUSE_SECONDS
        while True:
            try:
                with act_event(event.id, ActAuthority(None)):
                    moved = await self._apply(event)
                break
            except Exception:
                log.exception("voice event %s of guild %s failed; it is tried again in %.0f s",
                              event.event, event.subject, pause)
            await asyncio.sleep(pause)
            pause = min(2 * pause, _LONGEST_PAUSE_SECONDS)
        self._hub.note_event(event.subject, event.number)
        return Ended(OperationOutcome.COMPLETE, None if moved else "nothing_changed")

    async def _apply(self, event: PlaybackEvent) -> bool:
        guild, manager = event.subject, self._manager
        room = event.room
        if (event.event in ("connection_lost", "room_emptied")
                and self._hub.generation_for(guild) != event.generation):
            # She may have been moved since anybody looked. Where nothing is there any more, it
            # was this session's connection, whatever its last room.
            room = event.room if await self._hub.found(guild) else None
        if manager is None:
            ended = (event.event in ("connection_lost", "room_emptied")
                     and self._hub.generation_for(guild) == event.generation)
            if ended:
                self._hub.drop(guild)
            return ended
        if event.event == "connection_lost":
            await manager.on_voice_death(guild, generation=event.generation)
            return True
        if event.event == "room_emptied":
            await manager.on_voice_channel_emptied(
                guild, generation=event.generation, channel_id=room)
            return True
        if event.playback is None or event.event == "speech_finished":
            return False
        if event.event == "stream_failed":
            return await manager.on_stream_failed(
                guild, playback_id=event.playback, reason=event.reason)
        return await manager.on_track_finished(guild, playback_id=event.playback)


class VoicePlayer:
    """The `voice` operations and lists of the process with the player. `rooms` are the text rooms
    Nora may act in now, and `admits` says whether one of these accounts may ask in a room."""

    def __init__(
        self, *, tool: MusicToolBridge | None, manager: MusicPlayerManager | None,
        hub: VoiceControllerHub | None, rooms: Callable[[], Collection[str]],
        admits: Callable[[str, Collection[str]], bool],
    ) -> None:
        self._tool, self._manager = tool, manager
        self._hub = hub if hub is not None else VoiceControllerHub({})
        self._rooms, self._admits = rooms, admits
        self._events = VoiceEvents(manager, self._hub)

    @property
    def hub(self) -> VoiceControllerHub:
        return self._hub

    async def lists(self) -> list[PlayerListItem]:
        """What every player plays, those without a connection too."""
        return await asyncio.gather(*map(self._list, sorted(self._hub.guild_ids)))

    async def _list(self, guild: str) -> PlayerListItem:
        status = None if self._manager is None else await self._manager.status(guild)
        await self._hub.found(guild)
        now = None if status is None else _song(status.now_playing)
        room = self._hub.channel_for(guild)
        return PlayerListItem(
            id=guild, run=self._hub.generation_for(guild),
            room=None if room is None else RoomRef(id=room, name=None),
            state="idle" if status is None or now is None else (
                "paused" if status.paused else "playing"),
            now=now, next=[] if status is None else [
                SongItem(title=track.title, address=track.url) for track in status.queue])

    async def effect(self, request: OperationRequest) -> Ended:
        """Do one operation; whoever keeps the records asks this once for each identity."""
        asked = request.payload
        if isinstance(asked, PlaybackEvent):
            return await self._events.effect(request)
        if isinstance(asked, Say | Pause | Resume | SetVolume):
            if asked.subject not in self._hub.guild_ids:
                return _NO_CONNECTION
            if asked.run != self._hub.generation_for(asked.subject):
                return Ended(OperationOutcome.UNCERTAIN, EARLIER_RUN)
            if not any(room.partition("/")[0] == asked.subject for room in self._rooms()):
                return _NOT_ADMITTED
            return await (self._say(asked) if isinstance(asked, Say) else self._sound(asked))
        # A list is its server's, and is asked for only in one of that server's own rooms.
        if asked.room not in self._rooms() or asked.room.partition("/")[0] != asked.subject:
            return _NOT_ADMITTED
        if self._tool is None:
            return _NO_CONNECTION
        if isinstance(asked, Add):
            # Being in a voice room alone lets nobody ask for music.
            if not self._admits(asked.room, asked.accounts):
                return Ended(OperationOutcome.DENIED, "asker_not_admitted")
            return _told(await self._tool.play(
                conversation_id=asked.room, sender_ids=frozenset(asked.accounts),
                query_or_url=asked.wanted))
        if isinstance(asked, GoPast):
            return _told(await self._tool.skip(conversation_id=asked.room))
        if isinstance(asked, PutNext):
            return _told(await self._tool.top(
                conversation_id=asked.room, position=asked.position))
        if isinstance(asked, Clear):
            return _told(await self._tool.stop(conversation_id=asked.room))
        raise TypeError(f"no such operation: {asked.kind}")

    async def _say(self, asked: Say) -> Ended:
        try:
            audio = base64.b64decode(asked.audio, validate=True)
        except (binascii.Error, ValueError):
            audio = b""
        if not audio:
            return Ended(OperationOutcome.REJECTED, "broken_sound")
        if len(audio) > MAX_SOUND_BYTES:
            return Ended(OperationOutcome.REJECTED, "too_large")
        spoken = await self._hub.stream_speech(asked.subject, audio, asked.media_type)
        if spoken is Spoken.UNKNOWN:
            return Ended(OperationOutcome.UNCERTAIN)
        return Ended(OperationOutcome.COMPLETE) if spoken is Spoken.SAID else Ended(
            OperationOutcome.REJECTED, "not_said")

    async def _sound(self, asked: Pause | Resume | SetVolume) -> Ended:
        if self._manager is None:
            return _NOTHING_PLAYING
        try:
            if isinstance(asked, SetVolume):
                done = await self._manager.set_volume(asked.subject, asked.percent / 100)
            elif isinstance(asked, Pause):
                done = await self._manager.pause(asked.subject)
            else:
                done = await self._manager.resume(asked.subject)
        except VoiceControllerRefused as refused:
            return Ended(OperationOutcome.REJECTED, refused.reason)
        return Ended(OperationOutcome.COMPLETE) if done else _NOTHING_PLAYING


class _OnceAdopted:
    """The records of these operations, with no event taken before the connections of the start
    are: the controller tells it again, and it is then held against what there is."""

    def __init__(self, records: OperationRecords, hub: VoiceControllerHub, source: str) -> None:
        self._hub, self._source = hub, source
        self._submit, self.get = records.submit, records.get

    async def submit(self, request: OperationRequest, *, effect: Effect) -> OperationAnswer[Any]:
        asked = request.payload
        if (isinstance(asked, PlaybackEvent) and asked.subject in self._hub.guild_ids
                and not self._hub.adopted):
            return OperationAnswer(
                outcome=OperationOutcome.UNAVAILABLE, payload=None, complete=False,
                observed_at=datetime.now(UTC), source=self._source,
                scope=Scope(kind=ScopeKind.INSTALLATION), failed_sources=(self._source,))
        return await self._submit(request, effect=effect)


def player_part(
    player: VoicePlayer, *, records: Path, source: str,
) -> tuple[Sequence[CollectionRoute[Any]], Sequence[OperationRoute]]:
    """What the process with the player serves of `voice`, its records in the file `records`."""
    kept = _OnceAdopted(FileOperationRecords(records, source=source, keep=KEEP), player.hub, source)
    return (lists_route(player.lists, source=source),), (
        player_operations(kept, player.effect),)


def controller_events(
    manager: MusicPlayerManager | None, hub: VoiceControllerHub, *, records: Path, source: str,
) -> OperationRoute:
    """The one route a Nora that holds the connection herself serves to its controller."""
    kept = _OnceAdopted(FileOperationRecords(records, source=source, keep=KEEP), hub, source)
    return event_operations(kept, VoiceEvents(manager, hub).effect)

