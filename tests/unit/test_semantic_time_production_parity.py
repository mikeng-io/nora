"""The moving journey clock's rate and production's wall-clock parity."""

import ast
import importlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from nora.config import Config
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


def test_semantic_advance_is_monotonic_on_the_same_clock(monkeypatch):
    wall = datetime(2026, 9, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(obtain_mod, "wall_clock", lambda: wall)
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
    assert len(call.args) == 1 and call.keywords == []
