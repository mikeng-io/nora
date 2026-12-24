"""The write bridge's ceilings on social acts: spacing, an hour and a day, across restarts."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nora.domain.social_actions import (
    INSTAGRAM_RATE_LIMITS,
    MUTATIVE_CAPS,
    TIER1_CAPS,
    RateLimit,
    WriteCap,
)
from nora.infra.social.action_client import InstagramSocialActionAdapter
from nora.infra.social.write_backend import InstagramSessionWriteBackend
from nora.infra.social.write_state import ActionRateLimiter

_HOUR, _DAY = 3600.0, 86_400.0


class _Time:
    def __init__(self) -> None:
        self.now = 1_750_000_000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _limiter(path: Path, time: _Time, limit: RateLimit) -> ActionRateLimiter:
    """A new bridge process over the same state."""
    return ActionRateLimiter(
        {"like": limit, "unlike": limit}, path=path / "acts.sqlite3", clock=time,
        sleep=time.sleep, jitter_fn=lambda bound: bound)


async def test_every_ceiling_outlives_a_restart(tmp_path: Path) -> None:
    time, limit = _Time(), RateLimit(2, _HOUR, 10.0, 4.0, max_per_day=3)

    async def like() -> bool:
        return await _limiter(tmp_path, time, limit).acquire("primary", "like")

    start = time.now
    assert await like() and time.now == start + 4
    assert await like() and time.now == start + 18  # ten seconds after the first, and jitter
    assert not await like()
    time.now = start + _HOUR + 19
    assert await like()
    time.now = start + 3 * _HOUR
    assert not await like()  # the hour is free, the day is not
    assert await _limiter(tmp_path, time, limit).acquire("primary", "unlike")
    assert await _limiter(tmp_path, time, limit).acquire("other", "like")
    time.now = start + _DAY + 5
    assert await like()


async def test_a_call_that_would_stand_in_line_is_refused_at_once(tmp_path: Path) -> None:
    time, turn, waits = _Time(), asyncio.Event(), []

    async def waiting(seconds: float) -> None:
        waits.append(seconds)
        await turn.wait()

    limiter = ActionRateLimiter(
        {"like": RateLimit(50, _HOUR, 10.0, 4.0)}, path=tmp_path / "acts.sqlite3", clock=time,
        sleep=waiting, jitter_fn=lambda bound: bound)
    first = asyncio.create_task(limiter.acquire("primary", "like"))
    await asyncio.sleep(0)
    async with asyncio.timeout(5):
        assert [await limiter.acquire("primary", "like") for _ in range(5)] == [False] * 5
    turn.set()
    assert await first and waits == [4.0]


async def test_a_ceiling_that_cannot_be_read_refuses(tmp_path: Path) -> None:
    time, limit = _Time(), RateLimit(2, _HOUR)
    (tmp_path / "acts.sqlite3").write_text("not a database, and long enough to be read" * 20)
    assert not await _limiter(tmp_path, time, limit).acquire("primary", "like")
    (tmp_path / "acts.sqlite3").unlink()
    assert await _limiter(tmp_path, time, limit).acquire("primary", "like")


def test_every_verb_is_spaced_and_a_like_is_capped_by_day() -> None:
    assert set(INSTAGRAM_RATE_LIMITS) == MUTATIVE_CAPS
    for limit in INSTAGRAM_RATE_LIMITS.values():
        assert limit.min_spacing_seconds > 0 and limit.jitter_seconds > 0
    for cap in TIER1_CAPS:
        limit = INSTAGRAM_RATE_LIMITS[cap]
        assert limit.max_per_day is not None and limit.max_calls <= limit.max_per_day <= 30


def test_the_longest_wait_and_call_end_before_nora_stops_listening() -> None:
    limit = INSTAGRAM_RATE_LIMITS[WriteCap.LIKE]
    adapter = InstagramSocialActionAdapter(base_url="http://generated", auth_token="t")  # noqa: S106
    backend = InstagramSessionWriteBackend(base_url="http://generated", auth_token="t")  # noqa: S106
    assert (limit.min_spacing_seconds + limit.jitter_seconds + (backend._timeout.total or 0)
            < adapter._timeout_seconds)


def test_a_daily_ceiling_of_zero_is_a_mistake() -> None:
    with pytest.raises(ValueError, match="daily ceiling"):
        RateLimit(1, _HOUR, max_per_day=0)
