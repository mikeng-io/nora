"""Which parts the status read knows, and what each is read from."""

from __future__ import annotations

from typing import Any

from nora.app import status_api
from nora.app.status_api import recorded_parts
from nora.config import (
    OnlineConfig,
    PlatformsConfig,
    PresenceConfig,
    SignalPlatformConfig,
    SocialConfig,
)
from nora.domain.source_health import STATUS_SCOPE, HealthTrack, RecordedPart
from nora.presence.collector import MAX_BACKOFF_SECONDS
from tests.builders import override_config

MINUTE = 60_000


def _config(base: Any, **on: Any) -> Any:
    platforms = {"signal": {"enabled": True}, **on.pop("platforms", {})}
    signal = base.platforms.signal.model_copy(update=platforms.pop("signal"))
    assert isinstance(signal, SignalPlatformConfig)
    return override_config(base, {
        "platforms": PlatformsConfig(signal=signal, **platforms),
        "presence": PresenceConfig(**on.get("presence", {})),
        "online": OnlineConfig(**on.get("online", {})),
        "social": SocialConfig(**on.get("social", {})),
    })


def test_a_part_that_is_switched_off_is_absent(example_config: Any) -> None:
    assert [part.id for part in recorded_parts(_config(example_config))] == [
        "messages", "model", "platform.signal"]


def test_an_installation_without_a_bridge_has_no_part_for_her_work_on_messages(
    example_config: Any,
) -> None:
    direct = _config(example_config, platforms={"signal": {"enabled": True, "mode": "direct"}})
    assert [part.id for part in recorded_parts(direct)] == ["model", "platform.signal"]


def test_what_everyone_is_shown_of_each_part_is_no_more_than_the_design_says(
    example_config: Any,
) -> None:
    parts = recorded_parts(_config(
        example_config, platforms={"discord": {"enabled": True}},
        presence={"enabled": True, "managed_circle_ids": ("c1",)}, online={"enabled": True},
        social={"instagram": {"enabled": True}, "poll": {"enabled": True}}))
    assert {part.id: part.everyone for part in parts} == {
        "messages": "state_and_since", "model": "state_and_since",
        "platform.discord": "state_and_since", "platform.signal": "state_and_since",
        "positions": "state", "social": "state", "activity": "nothing"}
    assert RecordedPart("new", (), 0, 0).everyone == "nothing", "until somebody decided"


def test_every_part_that_is_switched_on_is_there_with_what_it_is_recorded_as(
    example_config: Any,
) -> None:
    parts = {part.id: part for part in recorded_parts(_config(
        example_config, platforms={"discord": {"enabled": True}, "telegram": {"enabled": True}},
        presence={"enabled": True, "managed_circle_ids": ("c1", "c2")}, online={"enabled": True},
        social={"instagram": {"enabled": True}, "poll": {"enabled": True, "tick_seconds": 600}},
    ))}
    assert {name: part.tracks for name, part in parts.items()} == {
        "activity": (HealthTrack("activity.discord", STATUS_SCOPE),
                     HealthTrack("activity.steam", STATUS_SCOPE)),
        "messages": (HealthTrack("messages", STATUS_SCOPE),),
        "model": (HealthTrack("model", STATUS_SCOPE),),
        "platform.discord": (HealthTrack("discord"),),
        "platform.signal": (HealthTrack("signal"),),
        "platform.telegram": (HealthTrack("telegram"),),
        "positions": (HealthTrack("presence", "c1"), HealthTrack("presence", "c2")),
        "social": (HealthTrack("social.instagram", STATUS_SCOPE),),
    }
    # Four readings missed, at the slowest pace each is written at, and never under 5 minutes.
    assert {name: part.silence_ms // MINUTE for name, part in parts.items()} == {
        "activity": 5, "messages": 5, "model": 5, "platform.discord": 5, "platform.signal": 5,
        "platform.telegram": 5, "positions": 20, "social": 40}


def test_a_platform_that_calls_her_is_read_at_a_sweep_and_stands_until_four_were_missed(
    example_config: Any,
) -> None:
    parts = {part.id: part for part in recorded_parts(_config(
        example_config, platforms={"telegram": {"enabled": True, "webhook": True}}))}
    assert {name: part.silence_ms // MINUTE for name, part in parts.items()} == {
        "messages": 5, "model": 5, "platform.signal": 5, "platform.telegram": 240}


def test_a_refused_circle_stands_as_long_as_the_collector_may_wait() -> None:
    assert status_api._POSITIONS_BACKOFF_MS == MAX_BACKOFF_SECONDS * 1000
