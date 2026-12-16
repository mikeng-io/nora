"""Track titles stay on one log line when tracks go stale or notifications run."""

from __future__ import annotations

import logging

from nora.domain.ports import ResolvedTrack
from tests.unit.test_music_player import _TRACK_A as _PLAYER_TRACK_A
from tests.unit.test_music_player import T0, _player
from tests.unit.test_music_player_manager import (
    _TRACK_A,
    _FakeVoiceSession,
    _manager,
    _RecordingNotify,
)

_TRACK_EVIL = ResolvedTrack(
    title="Track\nEVIL", stream_url="https://cdn.example/evil", duration_seconds=100,
    source="youtube", source_id="evil", locator="locator-evil",
)


async def test_stale_track_log_collapses_title_line_breaks(caplog) -> None:
    stale = ResolvedTrack(
        title="Gone\nTrack", stream_url="https://cdn.example/gone", duration_seconds=100,
        source="youtube", source_id="gone", locator="locator-gone",
    )
    player, _voice, _session = _player({"track a": _PLAYER_TRACK_A, "gone": stale})
    await player.play(query_or_url="track a", requested_by="miles", added_at=T0)
    await player.play(query_or_url="gone", requested_by="miles", added_at=T0)
    del player._source._tracks["locator-gone"]  # type: ignore[attr-defined]

    with caplog.at_level(logging.WARNING, logger="nora.music"):
        await player.skip()

    messages = [record.getMessage() for record in caplog.records]
    assert any("queued track no longer resolves" in message for message in messages)
    assert any("Gone Track" in message for message in messages)
    assert all("\n" not in message for message in messages)


async def test_notify_log_collapses_track_title_line_breaks(caplog) -> None:
    manager = _manager({"track a": _TRACK_A, "evil": _TRACK_EVIL})

    async def connect() -> _FakeVoiceSession:
        return _FakeVoiceSession()

    notify = _RecordingNotify()
    await manager.play(
        guild_id="guild-1", query_or_url="track a", requested_by="miles",
        added_at=T0, connect=connect, notify=notify,
        voice_channel_id="voice-channel-1", notify_channel_id="notify-channel-1",
    )
    await manager.play(
        guild_id="guild-1", query_or_url="evil", requested_by="miles", added_at=T0,
        connect=None,
    )

    with caplog.at_level(logging.INFO, logger="nora.music"):
        await manager.skip("guild-1")

    messages = [record.getMessage() for record in caplog.records]
    assert any("sending notification" in message for message in messages)
    assert any("Track EVIL" in message for message in messages)
    assert all("\n" not in message for message in messages)


async def test_notify_warning_log_collapses_track_title_line_breaks(caplog) -> None:
    manager = _manager({"track a": _TRACK_A, "evil": _TRACK_EVIL})

    async def connect() -> _FakeVoiceSession:
        return _FakeVoiceSession()

    await manager.play(
        guild_id="guild-1", query_or_url="track a", requested_by="miles",
        added_at=T0, connect=connect,
        voice_channel_id="voice-channel-1", notify_channel_id="notify-channel-1",
    )
    await manager.play(
        guild_id="guild-1", query_or_url="evil", requested_by="miles", added_at=T0,
        connect=None,
    )

    with caplog.at_level(logging.WARNING, logger="nora.music"):
        await manager.skip("guild-1")

    messages = [record.getMessage() for record in caplog.records]
    assert any("no notify closure" in message for message in messages)
    assert any("Track EVIL" in message for message in messages)
    assert all("\n" not in message for message in messages)
