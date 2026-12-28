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


def test_before_the_first_call_ends_it_is_known_that_none_did(answers, clock):
    clock.advance(86_400)
    assert answers.known() == ("not_asked", None)
    answers.went_wrong()
    assert answers.known() == ("unknown", None)
    answers.answered()
    assert answers.known() == ("up", None)


def test_without_a_model_nothing_else_is_said(clock):
    answers = ModelAnswers(clock, has_model=False)
    assert answers.known() == ("no_model", None)
    answers.failed(clock())
    clock.advance(86_400)
    assert answers.known() == ("no_model", None)


def test_an_answer_stands_however_long_nobody_asks(answers, clock):
    answers.answered()
    clock.advance(86_400)
    assert answers.known() == ("up", None)


def test_she_is_down_when_no_answer_came_for_minutes_after_the_first_failure(answers, clock):
    answers.answered()
    first = clock()
    for _ in range(3):  # she tries again by herself
        answers.failed(clock())
        clock.advance(PATIENCE_SECONDS / 3 - 1)
        assert answers.known() is None
    clock.t = first + PATIENCE_SECONDS
    assert answers.known() == ("down", first)
    clock.advance(86_400)
    assert answers.known() == ("down", first)


def test_the_first_failing_call_is_the_beginning_whichever_turn_ends_first(answers, clock):
    first = clock()
    clock.advance(50)
    answers.failed(clock())
    answers.failed(first)
    clock.t = first + PATIENCE_SECONDS
    assert answers.known() == ("down", first)


def test_the_first_answer_ends_it_and_the_next_failure_begins_anew(answers, clock):
    answers.failed(clock())
    clock.advance(600)
    answers.answered()
    assert answers.known() == ("up", None)
    clock.advance(600)
    again = clock()
    answers.failed(again)
    assert answers.known() is None
    clock.advance(PATIENCE_SECONDS)
    assert answers.known() == ("down", again)


def test_a_turn_that_gives_up_late_does_not_undo_an_answer_that_came_since(answers, clock):
    began = clock()
    clock.t = began + 10
    answers.answered()
    clock.t = began + 50
    answers.failed(began + 1)
    assert answers.known() == ("up", None)
    clock.advance(86_400)
    assert answers.known() == ("up", None)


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
    assert log.outcomes("model") == ["not_asked"] * 10
    answers.answered()
    await samples(3_600)
    assert log.outcomes("model")[10:] == ["up"] * 60

    failed_at = clock()
    answers.failed(failed_at)
    await samples(3_600)
    down = [row for row in log.rows if row.outcome == "down"]
    began = down[0].at_ms / 1000
    assert down[0].event == "transition" and 0 <= began - failed_at < 60 and began % 60 == 0
    assert len(down) >= 56, "and it goes on being recorded while nobody asks"
    assert log.rows[-1].at_ms >= (clock() - 70) * 1000
    assert {(row.source, row.scope) for row in log.rows} == {("model", STATUS_SCOPE)}
    assert {row.detail for row in log.rows} == {""}


async def test_an_outage_without_a_reading_before_it_is_dated_too(answers, clock):
    log = InMemorySourceHealthLog()
    recorder = AdapterHealthRecorder(log=log, metrics=Metrics(), clock=clock)
    answers.failed(clock())
    clock.advance(PATIENCE_SECONDS)
    await record_model(answers, recorder)
    assert [row.at_ms for row in log.rows] == [(FULL_MINUTE + 60) * 1000]


async def test_the_first_failure_ends_not_asked_and_an_outage_is_still_dated_from_it(
    answers, clock,
):
    log = InMemorySourceHealthLog()
    recorder = AdapterHealthRecorder(log=log, metrics=Metrics(), clock=clock)
    await record_model(answers, recorder)
    failed_at = clock()
    answers.failed(failed_at)
    for _ in range(int(PATIENCE_SECONDS) // 10 + 1):
        clock.advance(10)
        await record_model(answers, recorder)
    assert log.outcomes("model") == ["not_asked", "unknown", "down"]
    assert log.rows[-1].at_ms == (FULL_MINUTE + 60) * 1000, "the full minute after the failure"


def test_an_outage_is_recorded_before_the_last_good_reading_lapses(example_config):
    (model,) = (part for part in recorded_parts(example_config) if part.id == "model")
    # That reading may be a steady interval and a sample old when the failure comes.
    assert model.silence_ms > PATIENCE_SECONDS * 1000 + STEADY_READING_INTERVAL_MS + 10_000
