"""Which parts the status read knows, and the social login's own sign of life."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from nora.app import status_api
from nora.app.social_login_health import SocialLoginHealth
from nora.app.status_api import recorded_parts
from nora.config import (
    OnlineConfig,
    PlatformsConfig,
    PresenceConfig,
    SignalPlatformConfig,
    SocialConfig,
)
from nora.domain.social_stream import Failed, FailureKind
from nora.domain.source_health import OUTCOME_STATES, HealthTrack
from nora.obs.metrics import Metrics
from nora.presence.collector import MAX_BACKOFF_SECONDS
from nora.testing.stimuli import InMemorySourceHealthLog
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
    assert [part.id for part in recorded_parts(_config(example_config))] == ["platform.signal"]


def test_every_part_that_is_switched_on_is_there_with_what_it_is_recorded_as(
    example_config: Any,
) -> None:
    parts = {part.id: part for part in recorded_parts(_config(
        example_config, platforms={"discord": {"enabled": True}, "telegram": {"enabled": True}},
        presence={"enabled": True, "managed_circle_ids": ("c1", "c2")}, online={"enabled": True},
        social={"instagram": {"enabled": True}, "poll": {"enabled": True, "tick_seconds": 600}},
    ))}
    assert {name: part.tracks for name, part in parts.items()} == {
        "activity": (HealthTrack("activity.discord", None), HealthTrack("activity.steam", None)),
        "platform.discord": (HealthTrack("discord"),),
        "platform.signal": (HealthTrack("signal"),),
        "platform.telegram": (HealthTrack("telegram"),),
        "positions": (HealthTrack("presence", "c1"), HealthTrack("presence", "c2")),
        "social": (HealthTrack("social.instagram", None),),
    }
    assert {name for name, part in parts.items() if part.pooled} == {"activity"}
    # Four readings missed, at the slowest pace each is written at, and never under 5 minutes.
    assert {name: part.silence_ms // MINUTE for name, part in parts.items()} == {
        "activity": 5, "platform.discord": 5, "platform.signal": 5, "platform.telegram": 5,
        "positions": 20, "social": 40}


def test_a_refused_circle_stands_as_long_as_the_collector_may_wait() -> None:
    assert status_api._POSITIONS_BACKOFF_MS == MAX_BACKOFF_SECONDS * 1000


class _Login:
    def __init__(self) -> None:
        self.log = InMemorySourceHealthLog()
        self.health = SocialLoginHealth(
            network="instagram", log=self.log, metrics=Metrics(),
            clock=lambda: datetime(2026, 12, 23, tzinfo=UTC))

    async def tick(self, *results: Any, **standing: bool) -> str:
        """The outcome recorded for a tick whose calls ended in `results`."""
        self.health.begin_tick()
        for result in results:
            self.health.called(result)
        await self.health.end_tick(**{
            "locked": False, "halted": False, "paused": False, "stale": False, **standing})
        row = self.log.rows[-1]
        assert (row.source, row.scope, row.event) == ("social.instagram", "", "poll")
        return row.outcome


@pytest.mark.parametrize(("standing", "outcome", "state"), [
    ({}, "up", "ok"), ({"stale": True}, "stale_query", "degraded"),
    ({"paused": True, "stale": True}, "backed_off", "degraded"),
    ({"halted": True, "paused": True}, "halted", "unavailable"),
    ({"locked": True, "halted": True}, "locked", "unavailable"),
])
async def test_each_tick_records_how_the_login_stands(
    standing: dict[str, bool], outcome: str, state: str,
) -> None:
    assert await _Login().tick("answered", **standing) == outcome
    assert OUTCOME_STATES[outcome] == state


async def test_a_login_that_answers_nothing_is_not_recorded_as_up() -> None:
    login = _Login()
    down = Failed(FailureKind.UNAVAILABLE, "503")
    assert await login.tick(down, down) == "unavailable"
    assert await login.tick() == "unavailable", "with nothing due, the last answer still holds"
    assert await login.tick(down, "answered") == "up"


async def test_one_persons_account_says_nothing_of_the_login() -> None:
    login = _Login()
    assert await login.tick(Failed(FailureKind.NOT_FOUND, "404")) == "up"
    assert await login.tick(Failed(FailureKind.UNAVAILABLE, "bad_target")) == "up"
