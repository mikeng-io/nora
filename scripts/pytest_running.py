"""Say which tests still run after a while. A machine that is cut off tells nothing afterwards."""

from __future__ import annotations

import threading
import time

import pytest

#: Longer than nearly every test, and far shorter than what a machine of tests is given.
SECONDS = 120.0


class Running:
    def __init__(self, config: pytest.Config, seconds: float) -> None:
        self._config, self._seconds = config, seconds
        self._since: dict[str, float] = {}
        self._over = threading.Event()
        self._watch = threading.Thread(target=self._tell, name="tests-still-running", daemon=True)

    def pytest_sessionstart(self) -> None:
        self._watch.start()

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        self._since[nodeid] = time.monotonic()

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self._since.pop(nodeid, None)

    @pytest.hookimpl(optionalhook=True)
    def pytest_handlecrashitem(self, crashitem: str) -> None:
        self._since.pop(crashitem, None)  # It ended with its worker.

    def pytest_unconfigure(self) -> None:
        self._over.set()

    def _tell(self) -> None:
        told: set[str] = set()
        while not self._over.wait(self._seconds / 10):
            now = time.monotonic()
            for nodeid, since in list(self._since.items()):
                if now - since >= self._seconds and nodeid not in told:
                    told.add(nodeid)
                    out = self._config.get_terminal_writer()
                    out.line(f"\nstill running after {now - since:.0f} s: {nodeid}")
                    out.flush()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini("still_running_seconds", "Name a test that runs longer.", default=str(SECONDS))


def pytest_configure(config: pytest.Config) -> None:
    # Told by the process that started the workers; one that runs tests itself has its output held.
    if getattr(config.option, "numprocesses", None) and not hasattr(config, "workerinput"):
        config.pluginmanager.register(
            Running(config, float(config.getini("still_running_seconds"))), "tests-still-running")
