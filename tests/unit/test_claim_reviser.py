"""The standing reviser: when it looks, how it paces itself, and what it counts."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from nora.app.claim_reviser import ClaimReviser
from nora.app.plan_places import PlanPlaces
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.usage import usage_unit
from nora.memory import ClaimToRevise, WakeGroup
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.fakes import settle

PAUSE = 60.0


class _Claims:
    def __init__(self, count: int) -> None:
        self.held = [ClaimToRevise("u", f"claim-{n}", "fact", f"Generated note {n}", ("room",))
                     for n in range(count)]

    async def to_revise(self, limit):
        return self.held[:limit]

    async def fill(self, unit, looked_at):
        self.held = [claim for claim in self.held if claim.id not in looked_at]
        return sum(not parts.empty for parts in looked_at.values())


class _Model:
    def __init__(self) -> None:
        self.calls, self.away = 0, False

    async def complete(self, *, system, prompt):
        self.calls += 1
        if self.away:
            raise ConnectionError("generated")
        said = {"claims": [{"n": 1, "title": "Release 8.0.3", "attribute": "colour",
                            "value": "Blue"}]}
        return SimpleNamespace(content=json.dumps(said), finish_reason="stop", input_tokens=None,
                               output_tokens=None)


async def _spoken(_unit: str, _room: str | None) -> str:
    return "en"


class _Reviser:
    """One over so many claims, with a clock the test moves."""

    def __init__(self, count: int) -> None:
        self.now, self.claims, self.model, self.metrics = 0.0, _Claims(count), _Model(), Metrics()
        self.job = ClaimReviser(self.claims, self.model, lambda _: None, self.metrics,
                                language=_spoken, pause_seconds=PAUSE, mono=lambda: self.now,
                                zone=HONG_KONG)

    async def after(self, seconds: float) -> int:
        self.now += seconds
        self.job.poll()
        await self.job.drain()
        return self.model.calls


async def test_one_batch_a_pause_and_a_rest_when_nothing_is_due():
    reviser = _Reviser(12)
    assert [await reviser.after(s) for s in (0, PAUSE - 1, 1)] == [1, 1, 2]
    assert reviser.claims.held == []
    await reviser.after(PAUSE)
    reviser.claims = reviser.job._claims = _Claims(1)
    assert await reviser.after(PAUSE) == 2, "nothing was due, so it rests longer than a pause"
    assert await reviser.after(600) == 3


async def test_calls_that_fail_are_tried_ever_more_rarely_and_leave_the_claims_due():
    reviser = _Reviser(1)
    reviser.model.away = True
    assert [await reviser.after(s) for s in (0, PAUSE, PAUSE, 2 * PAUSE, 2 * PAUSE)] == [
        1, 1, 2, 2, 3]
    assert len(reviser.claims.held) == 1


async def test_it_counts_claims_calls_tokens_and_words_the_vocabulary_lacks():
    reviser = _Reviser(2)
    await reviser.after(0)
    shown = reviser.metrics.render()
    assert 'nora_claim_reviser_claims_total{outcome="filled"} 1.0' in shown
    assert 'nora_claim_reviser_claims_total{outcome="left"} 1.0' in shown
    assert 'nora_claim_reviser_calls_total{outcome="ok"} 1.0' in shown
    assert 'nora_claim_attribute_unknown_total{writer="reviser"} 1.0' in shown
    assert 'nora_claim_reviser_tokens_total{direction="in"}' in shown


class _Wakes:
    def __init__(self) -> None:
        self.waiting: tuple[WakeGroup, ...] = ()

    async def recover(self, now, bound, running=frozenset(), unit=None): ...

    async def groups(self, now, policy):
        return self.waiting, 0

    async def claim(self, group, now, policy):
        return None


async def test_a_batch_with_any_room_in_its_past_is_filed_under_no_unit():
    units: list[str | None] = []

    class Model(_Model):
        async def complete(self, *, system, prompt):
            units.append(usage_unit())
            return await super().complete(system=system, prompt=prompt)

    for rooms in ((), ((), ("signal:private",))):
        reviser = _Reviser(len(rooms) or 1)
        reviser.job._asked = Model()
        reviser.claims.held = [replace(claim, rooms=frozenset(came)) for claim, came in zip(
            reviser.claims.held, rooms or ((),), strict=True)]
        await reviser.after(0)
    assert (units[0], set(units[1:])) == ("u", {None})


async def test_the_reflection_loop_revises_only_while_no_pass_waits():
    reviser, wakes = _Reviser(1), _Wakes()
    short = Mock(yields=False, drain=AsyncMock())
    now = datetime(2026, 12, 24, 9, tzinfo=UTC)
    loop = WakePoller(wakes, None, Metrics(), lambda: now, config=CognitionConfig(),
                      upkeep=(reviser.job, short))
    wakes.waiting = (WakeGroup("u", None),)
    await loop.poll()
    await loop.poll("u")
    await loop.drain()
    assert reviser.model.calls == 0
    short.poll.assert_called_once_with()  # what needs no model does not wait
    assert not PlanPlaces.yields
    wakes.waiting = ()
    await loop.poll("u")
    await settle(5)
    assert reviser.model.calls == 0, "a poll of one unit belongs to a driver, not to the loop"
    await loop.poll()
    await loop.drain()
    assert reviser.model.calls == 1


def test_it_is_off_unless_the_installation_turns_it_on():
    assert not CognitionConfig().reviser.enabled
