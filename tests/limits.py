"""What a limit set with `asyncio.timeout`, `timeout_at` or `wait_for` means in a test. One of 1 to
15 s that Nora sets lasts twelve times as long, so only a hang uses it up. At night, one of at most
a second, hers or a test's, has passed as soon as something waits: a test that is red then needs a
quick machine. Give a limit it is not about a minute, and end one it is about with
`limits_end_once` or `SkippedTime`."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

ROOT = str(Path(__file__).resolve().parents[1])
NORA = f"{ROOT}/nora/"
SHORT, PASSED = 1.0, 1e-6
HERS, LONGER = 15.0, 12
#: A pause that a nudge ends early, not a limit on work.
PAUSE = f"{ROOT}/nora/app/loop_nudges.py"
#: What they prove is how much of a short limit was used, so it has to run.
MEASURED = (
    "test_a_turn_that_hung_until_its_deadline_is_not_run_again",
    "test_a_model_that_fails_late_is_not_run_again",
)

_timeout, _timeout_at, _wait_for = asyncio.timeout, asyncio.timeout_at, asyncio.wait_for


def meant(limit: float | None, asked_in: str, test: str, *, passed: bool) -> float | None:
    """How long `limit` lasts, asked for in this file and test."""
    own = asked_in.startswith(ROOT) and "/.venv/" not in asked_in and asked_in != PAUSE
    # Where a test moves the loop's time itself, no machine can use the limit up.
    moved = "time" in vars(asyncio.get_running_loop())
    if limit is None or limit <= 0 or not own or moved or any(name in test for name in MEASURED):
        return limit
    if limit <= SHORT:
        return PASSED if passed else limit
    return limit * LONGER if limit <= HERS and asked_in.startswith(NORA) else limit


def _meant(limit: float | None) -> float | None:
    return meant(limit, sys._getframe(2).f_code.co_filename,
                 os.environ.get("PYTEST_CURRENT_TEST", ""),
                 passed=os.environ.get("NORA_TEST_SHORT_LIMITS") == "passed")


def timeout(delay: float | None) -> asyncio.Timeout:
    return _timeout(_meant(delay))


def timeout_at(when: float | None) -> asyncio.Timeout:
    if when is None:
        return _timeout_at(None)
    now = asyncio.get_running_loop().time()
    left = _meant(when - now)
    return _timeout_at(when if left == when - now else now + left)


def wait_for(fut: Awaitable[Any], timeout: float | None) -> Awaitable[Any]:
    return _wait_for(fut, _meant(timeout))


def install() -> None:
    asyncio.timeout, asyncio.timeout_at = timeout, timeout_at
    asyncio.wait_for = wait_for  # type: ignore[assignment]
