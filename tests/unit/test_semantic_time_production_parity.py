"""The moving journey clock's rate and production's wall-clock parity."""

import importlib
from datetime import UTC, datetime, timedelta

from nora.subject.obtain import moving_semantic_clock, wall_clock

obtain_mod = importlib.import_module("nora.subject.obtain")


def test_the_moving_semantic_clock_starts_at_the_anchor_and_advances_at_wall_rate(
    monkeypatch,
):
    wall = [datetime(2026, 9, 1, 12, tzinfo=UTC)]
    monkeypatch.setattr(obtain_mod, "wall_clock", lambda: wall[0])
    start = datetime(2020, 1, 1, tzinfo=UTC)
    clock = moving_semantic_clock(start)

    assert clock() == start
    wall[0] += timedelta(seconds=2, milliseconds=250)
    assert clock() == start + timedelta(seconds=2, milliseconds=250)


def test_production_clock_remains_the_wall_clock():
    before = datetime.now(UTC) - timedelta(seconds=1)
    reading = wall_clock()
    after = datetime.now(UTC) + timedelta(seconds=1)
    assert before <= reading <= after
