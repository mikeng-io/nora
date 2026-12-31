from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from nora.agent.egress import scan_outside
from nora.agent.toolkit.results import _record
from nora.agent.toolkit.spec import _spec
from nora.domain.ports import MusicAsker, MusicBridges, MusicToolOutcome
from nora.memory import note_beside

log = logging.getLogger("nora.tools")


_MUSIC_OFF: Mapping[str, object] = {
    "status": "unavailable",
    "note": "I can't reach the music player right now. Say so, and don't pretend it worked.",
}

_MUSIC_NO_TAGGER: Mapping[str, object] = {
    "status": "unavailable",
    "note": "I couldn't tell who's asking, so I can't check your voice channel or "
    "your group. Say so, and don't guess either.",
}

_MUSIC_VOLUME_ELSEWHERE: Mapping[str, object] = {
    "status": "unavailable",
    "note": "The volume here belongs to the device that plays. Say to change it on "
    "that device or its speaker.",
}

_MUSIC_PAUSE_ON_DISCORD: Mapping[str, object] = {
    "status": "unavailable",
    "note": "Pausing on Discord is done with /music pause and /music resume. Say so.",
}

_MUSIC_REPORT: Mapping[str, str] = {
    "nothing_found": "Say so plainly, and don't guess.",
    "unavailable": "Say you couldn't, and don't guess or pretend it worked.",
}
#: For what may have been done: asked for again, it could be done twice.
_MUSIC_UNKNOWN = ("It is not known whether that was done, and it may still happen. Say so, and "
                  "read what is on before trying again.")


def _music_result(outcome: MusicToolOutcome) -> dict[str, object]:
    """Render a music outcome for the model."""
    result: dict[str, object] = {"status": outcome.status}
    if outcome.title is not None:
        result["title"] = outcome.title
    if outcome.url is not None:
        result["url"] = outcome.url
    if outcome.queued:
        result["queued"] = True
    if outcome.upcoming:
        result["next"] = list(outcome.upcoming)
    report = _MUSIC_UNKNOWN if outcome.uncertain else _MUSIC_REPORT.get(outcome.status, "")
    note = " ".join(part for part in (outcome.note, report) if part)
    if note:
        result["note"] = note
    return result


def _player(deps, bridges: MusicBridges) -> tuple[Any, dict[str, Any]] | None:
    """The one player this chat controls and who asks it; None when nobody can be named."""
    room = deps.room
    if room.platform == "discord":
        return bridges.voice, {"conversation_id": deps.conversation_id}
    if room.tagger is None:
        return None
    return bridges.group, {"asker": MusicAsker(
        person_id=room.tagger.person_id, platform=room.platform,
        conversation_id=deps.conversation_id,
        unit=deps._unit() if deps.conversation_type == "group" else None,
        opens=deps.unit_is_open)}


async def _asked(
    deps, music: MusicBridges | None, tool: str,
    call: Callable[[Any, dict[str, Any]], Awaitable[MusicToolOutcome]],
) -> tuple[MusicToolOutcome | None, dict[str, object]]:
    """Ask the chat's player and record how it went: the outcome, and the result for the model."""
    found = _player(deps, music or MusicBridges())
    if found is None or found[0] is None:
        _record(deps.metrics, tool, "unavailable")
        return None, dict(_MUSIC_NO_TAGGER if found is None else _MUSIC_OFF)
    try:
        outcome = await call(*found)
    except Exception:  # A tool must not raise into the loop.
        log.exception("%s failed", tool)
        outcome = None
    if outcome is None:
        _record(deps.metrics, tool, "unavailable")
        return None, dict(_MUSIC_OFF)
    _record(deps.metrics, tool, outcome.status)
    return outcome, _music_result(outcome)


def _make_music_play(deps):
    metrics = deps.metrics
    music = deps.music
    room = deps.room
    content_checks = deps.content_checks

    async def music_play(query: str) -> dict:
        """Play a song by name or YouTube link: in the voice channel on Discord,
        on the group's shared list elsewhere. Call this when someone asks for
        music.

        On Discord the asker must already be in a voice channel for a first
        track. `query` is a search term (the top match plays) or a URL. Only a
        real playlist URL (youtube.com/playlist?list=...) queues several tracks.
        For a playlist or a genre, find a real playlist page with web_search
        first, and fall back to a single video only if none turns up.

        Returns `status`: ok, nothing_found or unavailable, with a `note` on how
        to report it.

        Args:
            query: What to play: a search term, a video URL or a playlist URL.
        """
        on_discord = room.platform == "discord"
        sender_ids: frozenset[str] = frozenset()
        if on_discord and music is not None and music.voice is not None:
            if room.tagger is not None:
                asker = (room.platform, room.tagger.person_id)
                sender_ids = (deps.persons.platform_ids(*asker) if room.access is None
                              else await room.access.platform_ids(*asker))
            if not sender_ids:
                _record(metrics, "music_play", "unavailable")
                return dict(_MUSIC_NO_TAGGER)
        if kind := scan_outside(query, content_checks=content_checks):
            _record(metrics, "music_play", "unavailable", reason=kind)
            return {"status": "unavailable", "note": "Give a public song name or link."}
        accounts = {"sender_ids": sender_ids} if on_discord else {}
        outcome, result = await _asked(deps, music, "music_play", lambda player, who: player.play(
            query_or_url=query, **who, **accounts))
        if outcome is not None and outcome.status == "ok" and on_discord:
            # Her reply is the only announcement for a requested start. Distinguish queued music
            # from playback.
            result["note"] = (
                "Queued behind what is playing: say it is queued, not playing now."
                if outcome.queued
                else "Started playing now. Your reply is the only announcement the "
                "channel gets, so name the track."
            )
        return result

    return music_play


def _make_music_read(deps):
    music = deps.music

    async def music_read() -> dict:
        """Read what music is on: in this Discord voice channel, or on the
        group's shared list elsewhere. Call this when somebody asks about the
        music.

        Returns `status`: ok (`title` is on now; off Discord `next` lists what
        follows, in order), nothing_found or unavailable, with a `note`.
        """
        note_beside()  # What plays in a room is that room's; a group's list says whose it is.
        _, result = await _asked(
            deps, music, "music_read", lambda player, who: player.status(**who))
        return result

    return music_read


def _make_music_update(deps):
    metrics = deps.metrics
    music = deps.music
    room = deps.room

    async def music_update(
        position: int | None = None, volume: int | None = None, paused: bool | None = None,
    ) -> dict:
        """Move a queued track to play next, change the volume, or pause and
        resume. Call this when somebody asks to reorder, quieten, pause or
        resume the music.

        Use a position someone named or that was shown in this conversation;
        off Discord, music_read gives them in `next`. Give one argument per
        call.
        Returns status: ok, nothing_found or unavailable, with a note when needed.

        Args:
            position: The 1-based queue position to move to the front.
            volume: New volume from 0 to 200 (100 is normal). Discord only.
            paused: True pauses, false resumes. Not on Discord.
        """
        on_discord = room.platform == "discord"
        refused: Mapping[str, object] | None = None
        if sum(given is not None for given in (position, volume, paused)) != 1:
            refused = {"status": "unavailable",
                       "note": "Give one of a queue position, a volume or paused."}
        elif volume is not None and not 0 <= volume <= 200:
            refused = {
                "status": "unavailable",
                "note": "Volume must be between 0 and 200. Pick a number in that "
                "range, or ask what they want.",
            }
        elif volume is not None and not on_discord:
            refused = _MUSIC_VOLUME_ELSEWHERE
        elif paused is not None and on_discord:
            refused = _MUSIC_PAUSE_ON_DISCORD
        if refused is not None:
            _record(metrics, "music_update", "unavailable")
            return dict(refused)

        def _call(player: Any, who: dict[str, Any]) -> Awaitable[MusicToolOutcome]:
            if volume is not None:
                return player.set_volume(percent=volume, **who)
            if paused is not None:
                return player.stop(**who) if paused else player.resume(**who)
            return player.top(position=position, **who)

        _, result = await _asked(deps, music, "music_update", _call)
        return result

    return music_update


def _make_music_cancel(deps):
    music = deps.music

    async def music_cancel(scope: Literal["track", "queue"]) -> dict:
        """Skip the current track or turn the music off. Call this when
        somebody wants to skip the song or stop the music.

        Returns status: ok, nothing_found or unavailable, with a note when needed.

        Args:
            scope: Which part to cancel. Track skips the current song. Queue
                stops the music: on Discord it clears the queue, elsewhere it
                pauses and keeps the list.
        """
        if scope not in ("track", "queue"):
            _record(deps.metrics, "music_cancel", "unavailable")
            return {"status": "unavailable", "note": "Choose track or queue."}
        _, result = await _asked(
            deps, music, "music_cancel",
            lambda player, who: player.skip(**who) if scope == "track" else player.stop(**who))
        return result

    return music_cancel


def build(deps):
    music_play = _make_music_play(deps)
    music_read = _make_music_read(deps)
    music_update = _make_music_update(deps)
    music_cancel = _make_music_cancel(deps)
    return (
        _spec("music_play", music_play),
        _spec("music_read", music_read),
        _spec("music_update", music_update),
        _spec("music_cancel", music_cancel),
    )
