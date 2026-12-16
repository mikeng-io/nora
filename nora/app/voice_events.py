"""Deduplicate controller callbacks only after successful transitions so failed attempts remain
retryable. Validate current generation and playback before advancing music, under the manager's
per-guild lock: checked earlier, an event racing a skip would advance twice."""

from __future__ import annotations

import logging
from typing import Any

from nora.infra.voice.hub import VoiceControllerHub
from nora.memory import ActAuthority, act_event
from nora.platform.discord.music_manager import MusicPlayerManager

log = logging.getLogger("nora.app.voice_events")

_KNOWN_TYPES = frozenset({
    "track-finished", "stream-failed", "speech-finished",
    "voice-death", "channel-emptied",
})


def _str_field(body: dict[str, Any], key: str) -> str | None:
    value = body.get(key)
    return value if isinstance(value, str) and value else None


class VoiceEventConsumer:
    def __init__(self, manager: MusicPlayerManager, hub: VoiceControllerHub) -> None:
        self._manager = manager
        self._hub = hub

    async def consume(self, body: object) -> tuple[int, dict[str, Any]]:
        """Return 400 for malformed events and 200 for inapplicable ones. On processing failure
        return 500 without consuming the event ID so the controller can retry."""
        if not isinstance(body, dict):
            return 400, {"error": "body must be an object"}
        event_type = body.get("type")
        event_id = body.get("event_id")
        if (
            not isinstance(event_type, str) or not event_type
            or not isinstance(event_id, str) or not event_id
        ):
            return 400, {"error": "type and event_id are required"}
        if event_type not in _KNOWN_TYPES:
            return 400, {"error": f"unknown event type: {event_type}"}
        guild_id = body.get("guild_id")
        if not isinstance(guild_id, str) or not guild_id:
            return 400, {"error": "guild_id is required"}
        # Reject unknown guilds before updating sequence state because the private route lacks
        # authentication and arbitrary IDs could grow the map indefinitely.
        if guild_id not in self._hub.guild_ids:
            log.warning(
                "voice event %s (%s) names guild %s, which has no configured "
                "audio-controller ([speech.tts] sidecars) — refused",
                event_id, event_type, guild_id,
            )
            return 400, {"error": "unknown guild"}
        if self._hub.seen_event(event_id):
            return 200, {"status": "duplicate"}
        event_seq = body.get("event_seq")
        if isinstance(event_seq, int) and not isinstance(event_seq, bool):
            last = self._hub.last_event_seq(guild_id)
            if last is not None and event_seq > last + 1:
                log.warning(
                    "voice event seq gap for guild %s: last consumed %d, arrived "
                    "%d — %d event(s) may have been lost while nora was down",
                    guild_id, last, event_seq, event_seq - last - 1,
                )

        try:
            with act_event(event_id, ActAuthority(None)):
                status, payload = await self._process(event_type, guild_id, body)
        except Exception:
            # Leave failed transitions unconsumed so the controller outbox can retry.
            log.exception(
                "voice event %s (%s) for guild %s failed — left unconsumed for retry",
                event_id, event_type, guild_id,
            )
            return 500, {"error": "event processing failed; left unconsumed for retry"}
        # Commit the dedupe ONLY on success — and only now bookmark the
        # seq, so a failed delivery never moves the gap baseline forward.
        self._hub.consume_event_id(event_id)
        if isinstance(event_seq, int) and not isinstance(event_seq, bool):
            self._hub.note_event_seq(guild_id, event_seq)
        return status, payload

    async def _process(
        self, event_type: str, guild_id: str, body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if event_type == "speech-finished":
            return 200, {"status": "ok"}
        if event_type == "voice-death":
            # Check generation and drop under the guild lock before teardown so a delayed death
            # cannot kill a newer session.
            await self._manager.on_voice_death(
                guild_id, generation=_str_field(body, "generation"),
            )
            return 200, {"status": "ok"}
        if event_type == "channel-emptied":
            await self._manager.on_voice_channel_emptied(
                guild_id,
                generation=_str_field(body, "generation"),
                channel_id=_str_field(body, "channel_id"),
            )
            return 200, {"status": "ok"}

        # Check playback inside the manager's guild lock because a concurrent skip can make an
        # earlier match advance the queue twice.
        playback_id = body.get("playback_id")
        if not isinstance(playback_id, str):
            return 200, {"status": "stale"}
        if event_type == "stream-failed":
            # Re-resolve failed starts before advancing because playback never finished.
            handled = await self._manager.on_stream_failed(
                guild_id, playback_id=playback_id, reason=_str_field(body, "reason"),
            )
            return 200, {"status": "ok" if handled else "stale"}
        advanced = await self._manager.on_track_finished(guild_id, playback_id=playback_id)
        return 200, {"status": "ok" if advanced else "stale"}
