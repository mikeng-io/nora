"""Let testmon record with `sys.monitoring`, which costs a line once a test and not every time.

testmon avoids that core because a line is reported only the first time it runs; `restart_events`
at each test's start gives every test its own first time. The C tracer it picks instead books lines
of SQLAlchemy to our files when a greenlet switches."""

from __future__ import annotations

import sys

import pytest
from coverage import Coverage
from testmon import testmon_core


def _use_monitoring(cov: Coverage) -> None:
    cov.set_option("run:core", "sysmon")
    # It says what `start_testmon` below makes good.
    cov.set_option("run:disable_warnings", ["no-sysmon-context"])


def pytest_configure(config: pytest.Config) -> None:
    core = testmon_core.force_context_capable_core
    start = testmon_core.TestmonCollector.start_testmon

    def start_testmon(
        self: testmon_core.TestmonCollector, test_name: str, next_test_name: str | None = None,
    ) -> None:
        start(self, test_name, next_test_name)
        sys.monitoring.restart_events()

    def restore() -> None:
        testmon_core.force_context_capable_core = core
        testmon_core.TestmonCollector.start_testmon = start

    testmon_core.force_context_capable_core = _use_monitoring
    testmon_core.TestmonCollector.start_testmon = start_testmon
    config.add_cleanup(restore)
