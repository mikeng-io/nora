"""A function on AWS starts from a snapshot that may have waited for days. `deploy/aws/start.py`
gives Nora a clock that knows it."""

import random
import runpy
import time
from pathlib import Path

START = Path(__file__).resolve().parents[2] / "deploy/aws/start.py"


class _Machine:
    """The two clocks as AWS leaves them: held in a snapshot, only the wall clock goes on."""

    def __init__(self, monkeypatch) -> None:
        self.wall, self.running = 1_800_000_000.0, 3.0
        monkeypatch.setattr(time, "time", lambda: self.wall)
        monkeypatch.setattr(time, "monotonic", lambda: self.running)
        self.clock = runpy.run_path(str(START))["monotonic"]

    def runs(self, seconds: float) -> None:
        self.wall, self.running = self.wall + seconds, self.running + seconds


def test_what_was_kept_before_a_snapshot_is_as_old_as_it_is(monkeypatch):
    machine = _Machine(monkeypatch)
    before = machine.clock()
    machine.runs(2.0)
    assert machine.clock() - before == 2.0
    machine.wall += 86_400.0
    assert machine.clock() - before == 86_402.0
    machine.runs(1.0)
    assert machine.clock() - before == 86_403.0


def test_a_correction_of_the_wall_clock_does_not_move_it(monkeypatch):
    machine = _Machine(monkeypatch)
    before = machine.clock()
    for correction in (-3600.0, 0.5):
        machine.wall += correction
        assert machine.clock() == before


def test_two_copies_of_one_snapshot_draw_different_numbers(monkeypatch):
    """The ids of traces are such numbers: alike, two answers would be one trace."""
    machine = _Machine(monkeypatch)
    machine.clock()
    snapshot, wall = random.getstate(), machine.wall
    drawn = []
    for _copy in range(2):
        random.setstate(snapshot)
        machine.wall = machine.wall + 60.0
        machine.clock()
        drawn.append(random.getrandbits(128))
    assert drawn[0] != drawn[1] and machine.wall > wall
