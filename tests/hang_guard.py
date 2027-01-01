"""Each phase of each test ends some day. Without this one that hangs is cut off with its whole
machine, and nobody learns which test it was."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from scripts.ci_shards import NAMED_TEST_FILES

#: No measure of a test: the longest takes 160 s with its services standing still half the time.
SECONDS = 600
#: A measurement that runs by name fills its database with millions of rows first.
BY_NAME_SECONDS = 5400


def _waiting() -> Iterator[str]:
    """Each task of the running loop, and the line where it waits."""
    try:
        tasks = asyncio.all_tasks()
    except RuntimeError:  # no loop runs
        return
    for task in tasks:
        at: Any = task.get_coro()
        while (deeper := getattr(at, "cr_await", None)) is not None and hasattr(deeper, "cr_frame"):
            at = deeper
        if (frame := getattr(at, "cr_frame", None)) is not None:
            yield f"{task.get_name()}: {frame.f_code.co_filename}:{frame.f_lineno}"


@contextmanager
def ends(seconds: int = 120) -> Iterator[None]:
    """Break off what would never end. It is no measure: give the code so much that the right
    way takes a second and the wrong way hours."""
    def stop(*_: object) -> None:  # `except Exception` does not hold what it raises
        pytest.fail("\n  ".join([f"still at work after {seconds} seconds", *_waiting()]))

    before = signal.signal(signal.SIGALRM, stop)
    outer = signal.alarm(seconds)
    try:
        yield
    finally:
        signal.signal(signal.SIGALRM, before)
        signal.alarm(outer)  # one around this one goes on


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup() -> Iterator[None]:
    with ends(SECONDS):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    by_name = item.nodeid.partition("::")[0] in NAMED_TEST_FILES
    with ends(BY_NAME_SECONDS if by_name else SECONDS):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown() -> Iterator[None]:
    with ends(SECONDS):
        return (yield)
