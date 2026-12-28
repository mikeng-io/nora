"""What her own calls tell of her model (docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import pytest

from nora.app.source_health import STEADY_READING_INTERVAL_MS, AdapterHealthRecorder, record_model
from nora.app.status_api import recorded_parts
from nora.domain.model_answers import PATIENCE_SECONDS, ModelAnswers
from nora.domain.source_health import STATUS_SCOPE
from nora.obs.metrics import Metrics
from nora.testing.source_health import InMemorySourceHealthLog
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
    answers.went_wrong(clock())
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


def test_a_key_that_is_turned_away_is_told_at_once_and_until_the_first_answer(answers, clock):
    answers.answered()
    clock.advance(10)
    first = clock()
    answers.failed(first, "key")
    assert answers.known() == ("refused", first)
    clock.advance(86_400)
    answers.failed(clock())  # nothing came back, so what the provider said last still stands
    assert answers.known() == ("refused", first)
    answers.answered()
    assert answers.known() == ("up", None)
    answers.failed(clock())
    clock.advance(PATIENCE_SECONDS)
    assert answers.known() == ("down", clock() - PATIENCE_SECONDS), "that was of the last time"


def test_what_the_provider_says_last_is_why(answers, clock):
    first = clock()
    answers.failed(first, "key")
    answers.failed(clock(), "other")
    clock.advance(PATIENCE_SECONDS)
    assert answers.known() == ("down", first)


def test_a_refusal_that_may_be_of_something_else_is_believed_of_two_messages_when_it_lasts(
    answers, clock,
):
    answers.answered()
    first = clock()
    for _ in range(6):  # one message is tried so often
        answers.failed(clock(), "perhaps_key", message="one")
    clock.advance(PATIENCE_SECONDS - 1)
    assert answers.known() is None
    clock.advance(1)
    assert answers.known() == ("down", first), "it may be turned down for its words"
    answers.failed(clock(), "perhaps_key", message="another")
    assert answers.known() == ("refused", first)
    answers.failed(clock(), "perhaps_key", message="another")
    assert answers.known() == ("refused", first)


def test_two_messages_with_an_answer_between_them_were_each_turned_down_alone(answers, clock):
    answers.failed(clock(), "perhaps_key", message="one")
    clock.advance(1)
    answers.answered()
    clock.advance(1)
    second = clock()
    answers.failed(second, "perhaps_key", message="another")
    clock.advance(PATIENCE_SECONDS)
    assert answers.known() == ("down", second)


def test_two_messages_are_not_believed_before_it_lasts(answers, clock):
    answers.answered()
    for message in ("one", "another"):
        answers.failed(clock(), "perhaps_key", message=message)
    assert answers.known() is None


@pytest.mark.parametrize("since", ["an answer", "another key"])
def test_a_call_that_was_sent_before_says_nothing_of_what_came_since(clock, since):
    key = _Key("first")
    answers = ModelAnswers(clock, key=key)
    sent = answers.asks()
    clock.advance(5)
    if since == "an answer":
        answers.answered()
    else:
        key.name = "second"
        assert answers.known() == ("not_asked", None)
    was = answers.known()
    clock.advance(5)
    answers.went_wrong(sent)
    answers.failed(clock(), "key", sent=sent)
    clock.advance(PATIENCE_SECONDS)
    assert answers.known() == was


def test_a_call_with_a_new_key_counts_though_nobody_had_noticed_it_before(clock):
    key = _Key("first")
    answers = ModelAnswers(clock, key=key)
    answers.asks()
    key.name = "second"
    sent = answers.asks()
    clock.advance(5)
    answers.failed(clock(), "key", sent=sent)
    assert answers.known() == ("refused", clock())


class _Key:
    """Which key she has, by its name."""

    def __init__(self, name: str | None) -> None:
        self.name = name

    def __call__(self) -> str | None:
        return self.name


def test_with_another_key_nothing_that_was_known_of_the_last_one_holds(clock):
    key = _Key("first")
    answers = ModelAnswers(clock, key=key)
    began = clock()
    answers.failed(began, "key")
    clock.advance(60)
    key.name = "second"
    assert answers.known() == ("not_asked", None)
    answers.failed(began + 1, "key")  # a turn that began with the first one ends only now
    assert answers.known() == ("not_asked", None)
    answers.failed(clock(), "key")
    assert answers.known() == ("refused", clock()), "the second is no better"
    key.name = "third"
    answers.answered()
    assert answers.known() == ("up", None), "an answer of it counts, whoever noticed it first"


def test_without_a_key_she_is_down_before_anybody_writes_and_nothing_is_held_against_the_next(
    clock,
):
    key = _Key(None)
    answers = ModelAnswers(clock, key=key)
    assert answers.known() == ("down", None)
    answers.went_wrong(clock())
    answers.failed(clock())
    key.name = "first"
    assert answers.known() == ("not_asked", None)


@pytest.mark.parametrize("was", ["up", "refused"])
def test_a_key_that_was_paused_goes_on_as_it_was(clock, was):
    key = _Key("first")
    answers = ModelAnswers(clock, key=key)
    answers.answered()
    if was == "refused":
        answers.failed(clock(), "key")
    key.name = None
    assert answers.known() == ("down", None)
    answers.failed(clock())
    clock.advance(86_400)
    key.name = "first"
    assert (answers.known() or ("",))[0] == was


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
