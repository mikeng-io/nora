"""The moving journey clock's rate and production's wall-clock parity."""

import ast
import importlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from nora.config import Config
from nora.subject.obtain import moving_semantic_clock, wall_clock

obtain_mod = importlib.import_module("nora.subject.obtain")


def test_the_moving_semantic_clock_starts_at_the_anchor_and_advances_at_wall_rate(
    monkeypatch,
):
    elapsed = [1.0]
    monkeypatch.setattr(obtain_mod, "monotonic", lambda: elapsed[0])
    start = datetime(2020, 1, 1, tzinfo=UTC)
    clock = moving_semantic_clock(start)

    assert clock() == start
    elapsed[0] += 2.25
    assert clock() == start + timedelta(seconds=2, milliseconds=250)


def test_production_clock_remains_the_wall_clock():
    before = datetime.now(UTC) - timedelta(seconds=1)
    reading = wall_clock()
    after = datetime.now(UTC) + timedelta(seconds=1)
    assert before <= reading <= after


def test_semantic_advance_is_monotonic_on_the_same_clock(monkeypatch):
    monkeypatch.setattr(obtain_mod, "monotonic", lambda: 1.0)
    start = datetime(2020, 1, 1, tzinfo=UTC)
    clock = moving_semantic_clock(start)
    two_days = timedelta(days=2)
    assert clock.advance(two_days) == clock() == start + two_days
    with pytest.raises(ValueError, match="cannot move backwards"):
        clock.advance(start)
    assert clock() == start + two_days


def test_no_production_config_or_entry_point_sets_the_eval_clock():
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Config.model_validate({"semantic_clock": "generated"})
    path = Path(__file__).resolve().parents[2] / "nora" / "__main__.py"
    tree = ast.parse(path.read_text())
    builders = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name) and node.func.id == "build_dependencies"]
    call, = builders
    # The agent passes its boot config and whether she runs her loops, never a clock.
    assert len(call.args) == 1 and [k.arg for k in call.keywords] == ["boot_config", "loops"]


def test_a_replay_counts_the_time_that_passes_over_a_clock_change() -> None:
    """In Berlin the clock went back an hour at three on 25 October 2026."""
    berlin = ZoneInfo("Europe/Berlin")
    clock = moving_semantic_clock(datetime(2026, 10, 25, 1, 30, tzinfo=berlin))

    with clock.held():
        clock.advance(timedelta(hours=2))
        assert clock() >= datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
        assert clock().astimezone(berlin).hour == 2
        assert clock.advance_to(datetime(2026, 10, 25, 4, 30, tzinfo=berlin)) <= timedelta(hours=2)
