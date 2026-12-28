"""Each phase of each test ends some day. Without this one that hangs is cut off with its whole
machine, and nobody learns which test it was."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.fakes import ends

#: No measure of a test: the longest takes 160 s with its services standing still half the time.
SECONDS = 600


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup() -> Iterator[None]:
    with ends(SECONDS):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_call() -> Iterator[None]:
    with ends(SECONDS):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown() -> Iterator[None]:
    with ends(SECONDS):
        return (yield)
