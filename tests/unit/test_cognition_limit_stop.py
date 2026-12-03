"""A session whose loop stops at a bound is a FAILED session, never a closed one
(DEC-247, DEC-244).

Strands RETURNS normally when a loop hits `limit_turns`, `limit_total_tokens`
or `limit_output_tokens`, so «it returned» is not «it finished». Closing such a
session struck every item the model had not reached and reset the unit's
backoff: a human's message dropped for the model's runaway. Driven through the
real evaluator and the real session runner, the model scripted.

What each test would catch if the change were reverted is named in
`scripts/mutations/cognition-rounds.json`.
"""

from __future__ import annotations

from typing import Any

import pytest

from nora.app.cognition_session import CognitionRunResult
from nora.domain.stimuli import LIMIT_STOP_REASONS
from tests.unit.test_cognition_session_lifecycle import (
    Rig,
    ScriptedAgent,
    _rig,
    ok,
)


def _stops_at(reason: str):
    async def behaviour(agent: ScriptedAgent, tools: list[Any]) -> CognitionRunResult:
        return CognitionRunResult(stop_reason=reason)
    return behaviour


def _causes(rig: Rig) -> list[str]:
    return [o.cause for _, o in sorted(rig.stimuli.outcomes.items())]


async def _wake(rig: Rig, *, advance: float = 1) -> None:
    rig.clock.advance(advance)
    await rig.tick()
    await rig.settle()


def test_the_three_limit_reasons_are_the_three_strands_names():
    assert set(LIMIT_STOP_REASONS) == {
        "limit_turns", "limit_total_tokens", "limit_output_tokens",
    }


@pytest.mark.parametrize("reason", LIMIT_STOP_REASONS)
@pytest.mark.parametrize("with_memory", [False, True])
async def test_a_bounded_session_leaves_stimuli_pending(recorded_metrics, reason, with_memory):
    rig = _rig(agent=ScriptedAgent(script=[_stops_at(reason)]))
    if with_memory:
        from tests.unit.test_cognition_session_runner import wake_memory
        rig.runner._memory = wake_memory()
    for _ in range(3):
        await rig.say()
    await _wake(rig)

    assert rig.agent.calls == 1
    assert rig.ends() == ["failed"]
    assert _causes(rig) == ["infra"]
    assert reason in rig.detail()
    assert rig.carried() == []              # no carry row of any state
    view = await rig.stimuli.view(unit="u1", mode="live", now_ms=rig.clock.ms, limit=100)
    assert [s.id for s in view.pending] == [1, 2, 3]
    assert dict(view.carry) == {}
    assert view.mark is not None and view.mark.through_stimulus_id == 0
    assert recorded_metrics.get('nora.cognition.session.limit', limit=reason) == 1
    assert recorded_metrics.get('nora.cognition.session.ended', settlement="failed") == 1
    assert recorded_metrics.get('nora.cognition.session.ended', settlement="closed") == 0


@pytest.mark.parametrize("reason", LIMIT_STOP_REASONS)
async def test_a_limit_stop_backs_the_unit_off_and_repeated_ones_grow_it(reason):
    rig = _rig(agent=ScriptedAgent(script=[_stops_at(reason)]))
    await rig.say()
    await _wake(rig)
    view = await rig.stimuli.view(unit="u1", mode="live", now_ms=rig.clock.ms, limit=100)
    assert view.failures == 1

    # Inside the first backoff (the cooldown, 300 s) nothing wakes.
    rig.clock.advance(100)
    await rig.say(cues=("datetime",))
    assert await rig.tick() == []
    assert rig.agent.calls == 1

    # Past it, the same stimuli are the next agenda, and it stops again: the
    # streak is 2 and the wait doubles (600 s), so 400 s after is still inside.
    await _wake(rig, advance=250)
    assert rig.agent.calls == 2
    view = await rig.stimuli.view(unit="u1", mode="live", now_ms=rig.clock.ms, limit=100)
    assert view.failures == 2
    rig.clock.advance(400)
    await rig.say(cues=("datetime",))
    assert await rig.tick() == []
    assert rig.agent.calls == 2
    assert _causes(rig) == ["infra", "infra"]


async def test_a_session_that_ends_normally_still_closes_and_resets_the_streak(recorded_metrics):
    rig = _rig(agent=ScriptedAgent(script=[_stops_at("limit_turns"), ok]))
    await rig.say()
    await _wake(rig)
    assert rig.ends() == ["failed"]
    await _wake(rig, advance=400)
    assert rig.ends() == ["failed", "closed"]
    assert recorded_metrics.get('nora.cognition.session.limit', limit="limit_turns") == 1
    view = await rig.stimuli.view(unit="u1", mode="live", now_ms=rig.clock.ms, limit=100)
    assert list(view.pending) == []
    assert view.failures == 0


@pytest.mark.parametrize("with_memory", [False, True])
async def test_end_turn_consumes_stimuli_without_any_tool_call(with_memory):
    rig = _rig(agent=ScriptedAgent(script=[_stops_at("end_turn")]))
    if with_memory:
        from tests.unit.test_cognition_session_runner import wake_memory
        rig.runner._memory = wake_memory()
    await rig.say()
    await _wake(rig)
    assert rig.agent.calls == 1 and rig.ends() == ["closed"]
    view = await rig.stimuli.view(unit="u1", mode="live", now_ms=rig.clock.ms, limit=100)
    assert not view.pending and not view.carry
