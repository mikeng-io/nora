"""A run in which every limit of at most a second that Nora or a test sets with `asyncio.timeout`,
`timeout_at` or `wait_for` has passed as soon as something waits. A test that is red in it needs a
machine that never stands still: give a limit it is not about a minute, and end one it is about
with `limits_end_once` or `SkippedTime`."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Awaitable
from pathlib import Path
from typing import Any

ROOT = str(Path(__file__).resolve().parents[1])
SHORT, PASSED = 1.0, 1e-6
#: A pause that a nudge ends early, not a limit on work.
PAUSE = f"{ROOT}/nora/app/loop_nudges.py"
#: What they prove is how much of a short limit was used, so it has to run.
MEASURED = (
    "test_a_turn_that_hung_until_its_deadline_is_not_run_again",
    "test_a_model_that_fails_late_is_not_run_again",
)

_timeout, _timeout_at, _wait_for = asyncio.timeout, asyncio.timeout_at, asyncio.wait_for


def shortened(limit: float | None, asked_in: str, test: str) -> float | None:
    if limit is None or not 0 < limit <= SHORT:
        return limit
    own = asked_in.startswith(ROOT) and "/.venv/" not in asked_in and asked_in != PAUSE
    # Where a test moves the loop's time itself, no machine can use the limit up.
    moved = "time" in vars(asyncio.get_running_loop())
    return PASSED if own and not moved and not any(name in test for name in MEASURED) else limit


def _asked(limit: float | None) -> float | None:
    return shortened(limit, sys._getframe(2).f_code.co_filename,
                     os.environ.get("PYTEST_CURRENT_TEST", ""))


def timeout(delay: float | None) -> asyncio.Timeout:
    return _timeout(_asked(delay))


def timeout_at(when: float | None) -> asyncio.Timeout:
    now = asyncio.get_running_loop().time()
    return _timeout_at(when if when is None or _asked(when - now) != PASSED else now + PASSED)


def wait_for(fut: Awaitable[Any], timeout: float | None) -> Awaitable[Any]:
    return _wait_for(fut, _asked(timeout))


def install() -> None:
    asyncio.timeout, asyncio.timeout_at = timeout, timeout_at
    asyncio.wait_for = wait_for  # type: ignore[assignment]
