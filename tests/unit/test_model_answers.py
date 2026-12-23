"""What her own calls tell of her model (docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import pytest

from nora.app.source_health import STEADY_READING_INTERVAL_MS, AdapterHealthRecorder, record_model
from nora.app.status_api import recorded_parts
from nora.domain.model_answers import PATIENCE_SECONDS, ModelAnswers
from nora.domain.source_health import STATUS_SCOPE
from nora.obs.metrics import Metrics
from nora.testing.stimuli import InMemorySourceHealthLog
from tests.fakes import FakeClock

FULL_MINUTE = 1_790_000_040.0
assert FULL_MINUTE % 60 == 0


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(FULL_MINUTE + 20)


@pytest.fixture
def answers(clock: FakeClock) -> ModelAnswers:
    return ModelAnswers(clock)


def _fails(answers: ModelAnswers, clock: FakeClock, *, after: float = 1) -> None:
    """A turn that begins now and whose model fails `after` seconds."""
    asked_at = clock()
    clock.advance(after)
    answers.failed(asked_at=asked_at, failed_at=clock())


def test_nothing_is_known_before_the_first_call(answers, clock):
    clock.advance(86_400)
    assert answers.known() is None


def test_an_answer_stands_however_long_nobody_asks(answers, clock):
    answers.answered()
    clock.advance(86_400)
    assert answers.known() == (True, None)


def test_one_failure_alone_says_nothing_until_nobody_asked_for_minutes(answers, clock):
    answers.answered()
    _fails(answers, clock)
    clock.advance(PATIENCE_SECONDS - 1)
    assert answers.known() is None
    clock.advance(1)
    assert answers.known() == (False, FULL_MINUTE + 60)
    clock.advance(86_400)
    assert answers.known() == (False, FULL_MINUTE + 60)


def test_a_second_try_that_fails_is_an_outage_once_its_minute_is_over(answers, clock):
    _fails(answers, clock)
    _fails(answers, clock)
    assert answers.known() is None, "its beginning would be in the future"
    clock.t = FULL_MINUTE + 60
    assert answers.known() == (False, FULL_MINUTE + 60)


def test_turns_that_ran_beside_the_first_failure_are_no_second_try(answers, clock):
    began = clock()
    _fails(answers, clock)
    answers.failed(asked_at=began, failed_at=clock())
    clock.t = FULL_MINUTE + 60
    assert answers.known() is None


@pytest.mark.parametrize("failures", [1, 2])
def test_the_first_answer_ends_it_and_the_next_failure_begins_anew(answers, clock, failures):
    for _ in range(failures):
        _fails(answers, clock)
    clock.advance(600)
    answers.answered()
    assert answers.known() == (True, None)
    clock.t = FULL_MINUTE + 1_201
    _fails(answers, clock)
    clock.t = FULL_MINUTE + 1_260
    assert answers.known() is None, "one failure after an answer is one failure"
    clock.advance(PATIENCE_SECONDS)
    assert answers.known() == (False, FULL_MINUTE + 1_260)


async def test_what_is_known_is_recorded_each_minute_and_an_outage_from_when_it_began(
    answers, clock,
):
    log = InMemorySourceHealthLog()
    recorder = AdapterHealthRecorder(log=log, metrics=Metrics(), clock=clock)

    async def samples(seconds: int) -> None:
        for _ in range(seconds // 10):
            await record_model(answers, recorder)
            clock.advance(10)

    await samples(600)
    assert log.rows == [], "nothing is known, so nothing is claimed"
    answers.answered()
    await samples(3_600)
    assert len(log.rows) == 60 and set(log.outcomes("model")) == {"up"}

    failed_at = clock()
    _fails(answers, clock, after=0)
    await samples(3_600)
    down = [row for row in log.rows if row.outcome == "down"]
    began = down[0].at_ms / 1000
    assert down[0].event == "transition" and 0 <= began - failed_at < 60 and began % 60 == 0
    assert len(down) >= 56, "and it goes on being recorded while nobody asks"
    assert log.rows[-1].at_ms >= (clock() - 60) * 1000 - 10_000
    assert {(row.source, row.scope) for row in log.rows} == {("model", STATUS_SCOPE)}
    assert {row.detail for row in log.rows} == {""}


def test_the_wait_for_a_second_try_is_over_before_the_last_good_reading_lapses(example_config):
    (model,) = (part for part in recorded_parts(example_config) if part.id == "model")
    # The last good reading may be a steady interval and a sample old when the failure comes.
    assert model.silence_ms > PATIENCE_SECONDS * 1000 + STEADY_READING_INTERVAL_MS + 10_000
