"""Which runs that lost their room run again, though a send of theirs was already noted."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nora.domain.room_hold import CURRENT_HOLD
from nora.engagement.run_again import RunAgain


async def _ends(
    ended: str, *, lost: bool = True, spoke: bool = False, acted: bool = False,
    spent: float = 0.0, durable: bool = True,
) -> tuple[list[bool], bool, str]:
    """What a run that began a send notes, whether its outcome is kept, and its disposition."""
    noted: list[bool] = []

    async def note(owed: bool) -> bool:
        noted.append(owed)
        return True

    permit: Any = SimpleNamespace(let_out=True, unanswered=False)
    run = RunAgain(permit, durable=durable, note=note)
    bound = CURRENT_HOLD.set(SimpleNamespace(lost=lost, spoke=spoke))  # type: ignore[arg-type]
    try:
        assert await run.begin()
        run.calls.any = acted
        run.end({"value": ended}, spent)
        put_off = run.put_off
        return noted, put_off, await run.settle(ended)
    finally:
        CURRENT_HOLD.reset(bound)


@pytest.mark.parametrize("ended", ["vetoed", "llm_error", "handler_error"])
async def test_a_run_whose_send_never_left_is_owed_again(ended):
    assert await _ends(ended) == ([False, True], True, ended)


@pytest.mark.parametrize("why", [
    {"lost": False}, {"spoke": True}, {"acted": True}, {"durable": False}])
async def test_a_run_that_kept_its_room_or_did_something_is_not(why):
    assert await _ends("vetoed", **why) == ([False], False, "vetoed")


@pytest.mark.parametrize(("ended", "spent", "told"), [
    ("silent", 0.0, "silent"), ("message_send", 0.0, "message_send"),
    ("llm_error", 0.9, "timed_out")])
async def test_an_end_of_its_own_stands_also_without_the_room(ended, spent, told):
    assert await _ends(ended, spent=spent) == ([False], False, told)
