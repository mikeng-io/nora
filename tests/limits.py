"""What a limit set with `asyncio.timeout`, `wait_for` or `Timeout.reschedule` means in a test. One
of 1 to 15 s that Nora sets lasts twelve times as long, so only a hang uses it up. At night, one of
at most a second, hers or a test's, has passed as soon as something waits: a test that is red then
needs a quick machine. Give a limit it is not about a minute, and end one it is about with
`limits_end_once` or `SkippedTime`. What `timeout_at` has left says nothing of its limit."""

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

_wait_for = asyncio.wait_for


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


def _meant(limit: float | None, asked_in: str) -> float | None:
    return meant(limit, asked_in, os.environ.get("PYTEST_CURRENT_TEST", ""),
                 passed=os.environ.get("NORA_TEST_SHORT_LIMITS") == "passed")


def _asker() -> str:
    return sys._getframe(2).f_code.co_filename


class Limit(asyncio.Timeout):  # type: ignore[misc]  # final to a type checker only
    def reschedule(self, when: float | None) -> None:
        now = asyncio.get_running_loop().time()
        lasts = None if when is None else _meant(when - now, _asker())
        super().reschedule(when if when is None or lasts == when - now else now + lasts)


def timeout(delay: float | None) -> asyncio.Timeout:
    lasts = _meant(delay, _asker())
    return Limit(None if lasts is None else asyncio.get_running_loop().time() + lasts)


def wait_for(fut: Awaitable[Any], timeout: float | None) -> Awaitable[Any]:
    return _wait_for(fut, _meant(timeout, _asker()))


def install() -> None:
    asyncio.timeout, asyncio.wait_for = timeout, wait_for  # type: ignore[assignment]


def graph_reads_last() -> None:
    """The same for a graph read's budget, once a test has imported it: its deadline is set first,
    and a machine may stand still before a limit takes it."""
    engine = sys.modules.get("nora.memory.domain.query_engine")
    budget: Any = getattr(engine, "GraphReadBudget", None)
    if budget is None or isinstance(vars(budget)["seconds"], property):
        return
    slot = vars(budget)["seconds"]

    def seconds(self: Any) -> float:
        own: float = slot.__get__(self)
        try:
            test = os.environ.get("PYTEST_CURRENT_TEST", "")
            return meant(own, NORA, test, passed=False) or own
        except RuntimeError:  # read outside a loop
            return own

    budget.seconds = property(seconds, slot.__set__)
