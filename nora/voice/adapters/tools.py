from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Literal

from nora.agent.egress import scan_outside
from nora.agent.toolkit.results import _record
from nora.agent.toolkit.spec import _spec
from nora.domain.ports import (
    MusicToolOutcome,
)

log = logging.getLogger("nora.tools")


_MUSIC_NOT_DISCORD: Mapping[str, object] = {
    "status": "unavailable",
    "note": "Music only works in a Discord voice channel. Say you can't play music "
    "here, and don't pretend to.",
}

_MUSIC_OFF: Mapping[str, object] = {
    "status": "unavailable",
    "note": "I can't reach the music player right now. Say so, and don't pretend it worked.",
}

_MUSIC_NO_TAGGER: Mapping[str, object] = {
    "status": "unavailable",
    "note": "I couldn't tell who's asking, so I can't check your voice channel. "
    "Say so, and don't guess a channel.",
}

_MUSIC_REPORT: Mapping[str, str] = {
    "nothing_found": "Say so plainly, and don't guess.",
    "unavailable": "Say you couldn't, and don't guess a channel or pretend it worked.",
}


def _music_result(outcome: MusicToolOutcome) -> dict[str, object]:
    """Render a `MusicToolOutcome` into the model-facing tool result — only"""
    result: dict[str, object] = {"status": outcome.status}
    if outcome.title is not None:
        result["title"] = outcome.title
    if outcome.url is not None:
        result["url"] = outcome.url
    if outcome.queued:
        result["queued"] = True
    report = _MUSIC_REPORT.get(outcome.status, "")
    note = " ".join(part for part in (outcome.note, report) if part)
    if note:
        result["note"] = note
    return result


def _make__music_sender_ids(deps):
    persons = deps.persons
    room = deps.room

    def _music_sender_ids() -> frozenset[str]:
        """The tagger's raw Discord ids — `MusicToolBridge.play`'s"""
        tagger = room.tagger
        if tagger is None:
            return frozenset()
        return persons.platform_ids(room.platform, tagger.person_id)

    return _music_sender_ids


def _make_music_play(deps):
    conversation_id = deps.conversation_id
    metrics = deps.metrics
    music = deps.music
    room = deps.room
    _music_sender_ids = _make__music_sender_ids(deps)

    content_checks = deps.content_checks

    async def music_play(query: str) -> dict:
        """Play a search term or a YouTube link in the asker's Discord voice
        channel. Call this when someone asks you to play music.

        The asker must already be in a voice channel for a first track.
        `query` is a search term (the top YouTube match plays) or a URL. Only a
        real playlist URL (youtube.com/playlist?list=...) queues several tracks;
        a long video titled as a playlist is still one track. For a playlist or
        a genre, find a real playlist page with web_search first, and fall back
        to a single video only if none turns up.

        Returns `status`: ok, nothing_found or unavailable, with a `note` on how
        to report it.

        Args:
            query: What to play: a search term, a video URL or a playlist URL.
        """
        if room.platform != "discord":
            _record(metrics, "music_play", "unavailable")
            return dict(_MUSIC_NOT_DISCORD)
        if music is None:
            _record(metrics, "music_play", "unavailable")
            return dict(_MUSIC_OFF)
        sender_ids = _music_sender_ids()
        if not sender_ids:
            _record(metrics, "music_play", "unavailable")
            return dict(_MUSIC_NO_TAGGER)
        if kind := scan_outside(query, content_checks=content_checks):
            _record(metrics, "music_play", "unavailable", reason=kind)
            return {"status": "unavailable", "note": "Give a public song name or link."}
        try:
            outcome = await music.play(
                conversation_id=conversation_id,
                sender_ids=sender_ids,
                query_or_url=query,
            )
        except Exception:  # a tool never raises into the loop (R-5)
            log.exception("music_play failed")
            outcome = None
        if outcome is None:
            _record(metrics, "music_play", "unavailable")
            return dict(_MUSIC_OFF)
        _record(metrics, "music_play", outcome.status)
        result = _music_result(outcome)
        if outcome.status == "ok":
            # How to report a start (ADR 0015 §3), per `queued`: the system posts
            # no «Now playing» line for a session started by request, so her reply
            # is the only announcement, and «queued» must never be said as «now
            result["note"] = (
                "Queued behind what is playing: say it is queued, not playing now."
                if outcome.queued
                else "Started playing now. Your reply is the only announcement the "
                "channel gets, so name the track."
            )
        return result

    return music_play


def _make_music_read(deps):
    conversation_id = deps.conversation_id
    metrics = deps.metrics
    music = deps.music
    room = deps.room

    async def music_read() -> dict:
        """Read what is playing in this Discord voice channel. Call this when
        somebody asks what song is on.

        Returns `status`: ok (`title` is the track playing now), nothing_found
        or unavailable, with a `note` when it is not ok.
        """
        if room.platform != "discord":
            _record(metrics, "music_read", "unavailable")
            return dict(_MUSIC_NOT_DISCORD)
        if music is None:
            _record(metrics, "music_read", "unavailable")
            return dict(_MUSIC_OFF)
        try:
            outcome = await music.status(conversation_id=conversation_id)
        except Exception:  # a tool never raises into the loop (R-5)
            log.exception("music_read failed")
            outcome = None
        if outcome is None:
            _record(metrics, "music_read", "unavailable")
            return dict(_MUSIC_OFF)
        _record(metrics, "music_read", outcome.status)
        return _music_result(outcome)

    return music_read


def _make_music_update(deps):
    conversation_id = deps.conversation_id
    metrics = deps.metrics
    music = deps.music
    room = deps.room

    async def music_update(position: int | None = None, volume: int | None = None) -> dict:
        """Move a queued track to play next or change the volume. Call this when
        somebody asks to reorder a track or make the music louder or quieter.

        Use a position someone named or that was shown in this conversation.
        Returns status: ok, nothing_found or unavailable, with a note when needed.

        Args:
            position: The 1-based queue position to move to the front.
            volume: New volume from 0 to 200 (100 is normal).
        """
        if (position is None) == (volume is None):
            _record(metrics, "music_update", "unavailable")
            return {"status": "unavailable", "note": "Give either a queue position or a volume."}
        if volume is not None and not 0 <= volume <= 200:
            _record(metrics, "music_update", "unavailable")
            return {
                "status": "unavailable",
                "note": "Volume must be between 0 and 200. Pick a number in that "
                "range, or ask what they want.",
            }
        if room.platform != "discord":
            _record(metrics, "music_update", "unavailable")
            return dict(_MUSIC_NOT_DISCORD)
        if music is None:
            _record(metrics, "music_update", "unavailable")
            return dict(_MUSIC_OFF)
        try:
            if volume is not None:
                outcome = await music.set_volume(conversation_id=conversation_id, percent=volume)
            else:
                outcome = await music.top(conversation_id=conversation_id, position=position)
        except Exception:
            log.exception("music_update failed")
            outcome = None
        if outcome is None:
            _record(metrics, "music_update", "unavailable")
            return dict(_MUSIC_OFF)
        _record(metrics, "music_update", outcome.status)
        return _music_result(outcome)

    return music_update


def _make_music_cancel(deps):
    conversation_id = deps.conversation_id
    metrics = deps.metrics
    music = deps.music
    room = deps.room

    async def music_cancel(scope: Literal["track", "queue"]) -> dict:
        """Skip the current track or stop the music and leave voice. Call this
        when somebody wants to skip the song or turn the music off.

        Returns status: ok, nothing_found or unavailable, with a note when needed.

        Args:
            scope: Which part to cancel. Track skips the current song, queue
                stops playback and leaves the Discord voice channel.
        """
        if scope not in ("track", "queue"):
            _record(metrics, "music_cancel", "unavailable")
            return {"status": "unavailable", "note": "Choose track or queue."}
        if room.platform != "discord":
            _record(metrics, "music_cancel", "unavailable")
            return dict(_MUSIC_NOT_DISCORD)
        if music is None:
            _record(metrics, "music_cancel", "unavailable")
            return dict(_MUSIC_OFF)
        try:
            cancel = music.skip if scope == "track" else music.stop
            outcome = await cancel(conversation_id=conversation_id)
        except Exception:
            log.exception("music_cancel failed")
            outcome = None
        if outcome is None:
            _record(metrics, "music_cancel", "unavailable")
            return dict(_MUSIC_OFF)
        _record(metrics, "music_cancel", outcome.status)
        return _music_result(outcome)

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
