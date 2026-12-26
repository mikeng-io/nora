"""A function on AWS starts from a snapshot that may have waited for days. `deploy/aws/start.py`
gives Nora a clock that knows it."""

import random
import runpy
import subprocess
import sys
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


def test_a_correction_of_the_wall_clock_does_not_move_it_or_hide_a_later_wait(monkeypatch):
    machine = _Machine(monkeypatch)
    before = machine.clock()
    for correction in (-3600.0, 0.5):
        machine.wall += correction
        assert machine.clock() == before
    machine.wall += 20.0
    assert machine.clock() - before == 20.0


def test_nora_and_what_she_loads_read_that_clock(tmp_path):
    (tmp_path / "probe.py").write_text(
        "import asyncio, sys\nfrom time import monotonic\n"
        "async def main(): return asyncio.get_running_loop().time()\n"
        "print(sys.argv[1:], 'held in a snapshot' in (monotonic.__doc__ or ''),"
        " abs(asyncio.run(main()) - monotonic()) < 60)\n")
    said = subprocess.run(  # noqa: S603 — this repository's own file
        [sys.executable, "-c", "import runpy; runpy.run_path("
         f"{str(START)!r})['run']('probe', 'work-door')"],
        cwd=tmp_path, capture_output=True, text=True, check=True).stdout
    assert said == "['--config', '/tmp/nora/config.toml', 'work-door'] True True\n"


def test_the_web_apps_function_holds_all_the_door_is_made_of_before_it_serves_a_page():
    """AWS takes its snapshot once the pages are served, and there nothing of the door may be
    started or read: no address is known then, and copies would share what it made."""
    said = subprocess.run(  # noqa: S603 — this repository's own file
        [sys.executable, "-c", "import os, runpy, subprocess, sys\n"
         "def serving(command, **_):\n"
         "    clocks = {getattr(sys.modules[n], 'monotonic').__module__ for n in ("
         "'nora.infra.work_queue', 'nora.memory.app.retrieval')}\n"
         "    print(command[0], 'nora.app.public_door' in sys.modules,"
         " 'nora.people.wire' in sys.modules, 'nora.music.wire' in sys.modules, clocks,"
         " 'nora.app.public_door_process' in sys.modules, flush=True)\n"
         "    os._exit(0)\n"
         "subprocess.Popen = serving\n"
         "sys.argv = ['start.py', 'nora.app.public_door_process']\n"
         f"runpy.run_path({str(START)!r}, run_name='__main__')"],
        env={"HOME": "/nowhere"},  # what the function is told is not asked for yet either
        capture_output=True, text=True, timeout=60)
    # Her clock is the function's own, and the door itself is left for `run` to begin once.
    assert said.stdout == "/opt/nora/caddy True True True {'__main__'} False\n", said.stderr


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
