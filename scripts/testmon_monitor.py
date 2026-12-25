"""Let testmon record with `sys.monitoring`, which costs a line once a test and not every time.

testmon asks coverage for its C tracer, because the `sys.monitoring` core reports a line only the
first time it runs and the tests after that one would lose it. Turning the reported lines on again
at the start of each test gives every test its own first time.
"""

from __future__ import annotations

import sys

import pytest
from testmon import testmon_core


def pytest_configure(config: pytest.Config) -> None:
    core, start = testmon_core.COVERAGE_CORE, testmon_core.TestmonCollector.start_testmon

    def start_testmon(
        self: testmon_core.TestmonCollector, test_name: str, next_test_name: str | None = None,
    ) -> None:
        start(self, test_name, next_test_name)
        sys.monitoring.restart_events()

    def restore() -> None:
        testmon_core.COVERAGE_CORE = core
        testmon_core.TestmonCollector.start_testmon = start

    testmon_core.COVERAGE_CORE = "sysmon"
    testmon_core.TestmonCollector.start_testmon = start_testmon
    config.add_cleanup(restore)
