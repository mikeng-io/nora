"""What one coverage test concludes from a source's readings."""

import json
from dataclasses import replace

import pytest

from nora.domain.rollup import HealthRow
from nora.domain.source_coverage import CoverageReference, judge

_START, _END, _GAP = 1_000, 1_600, 200
_PHONE = (("presence", "near"),)
_ALL = (("presence", "near"), ("presence", "far"), ("signal", ""))


def _reference(sources=_PHONE, rule="silence", start=_START, end=_END):
    return CoverageReference(
        rule, sources, start, end, observed_ms=end, recorded_ms=end, max_gap_ms=_GAP)


def _polls(*at, scope="near", failed=()):
    return [HealthRow("presence", scope, "poll", "timeout" if ms in failed else "ok", ms)
            for ms in at]


def _adapter(*readings):
    return [HealthRow("signal", "", "transition", outcome, ms) for ms, outcome in readings]


@pytest.mark.parametrize(("polls", "state"), [
    (_polls(900, 1_100, 1_300, 1_500), "covered"),
    (_polls(900, 1_100, 1_300, 1_500, failed=(1_300,)), "outage"),
    (_polls(900, 1_100, 1_300, 1_500, failed=(900,)), "outage"),
    (_polls(1_100, 1_300, 1_500), "unknown"),
    (_polls(800, 1_000, 1_200, 1_400), "covered"),
    (_polls(800, 1_000, 1_200, 1_399), "unknown"),
    (_polls(800, 1_000, 1_201, 1_401), "unknown"),
    (_polls(799, 1_000, 1_200, 1_400), "unknown"),
    ([], "unknown"),
], ids=[
    "a still phone", "a failure between successes", "entering in failure", "no predecessor",
    "every gap at the limit", "the last gap one over", "an inner gap one over",
    "the first gap one over", "nothing read",
])
def test_polls_cover_an_interval_only_without_a_failure_or_a_gap_over_the_limit(polls, state):
    assert judge(_reference(), polls).state == state


@pytest.mark.parametrize(("readings", "silence", "deadline"), [
    ([(900, "up"), (1_100, "up"), (1_300, "up"), (1_500, "up")], "covered", "covered"),
    ([(900, "up")], "unknown", "unknown"),
    ([(900, "up"), (1_100, "up"), (1_300, "up"), (1_399, "up")], "unknown", "covered"),
    ([(900, "up"), (1_100, "up"), (1_301, "up"), (1_500, "up")], "unknown", "covered"),
    ([(900, "down"), (1_100, "up")], "outage", "outage"),
    ([(900, "up"), (1_100, "down"), (1_200, "up")], "outage", "outage"),
    ([(900, "up"), (1_100, "unknown"), (1_200, "up")], "unknown", "unknown"),
    ([(1_000, "up")], "unknown", "unknown"),
], ids=[
    "read all the time", "up before and never read again", "silent before the end",
    "silent in the middle", "down at the start",
    "recovered within", "a sample that failed", "first read at the start",
])
def test_an_adapter_covers_an_interval_only_if_it_was_up_and_reported_throughout(
    readings, silence, deadline,
):
    for rule, state in (("silence", silence), ("deadline", deadline)):
        reference = _reference((("signal", ""),), rule)
        assert judge(reference, _adapter(*readings)).state == state, rule


def test_one_unproved_source_among_several_leaves_the_whole_interval_unproved():
    near = _polls(900, 1_100, 1_300, 1_500)
    far = _polls(900, 1_100, 1_300, 1_500, scope="far")
    signal = _adapter((900, "up"), (1_100, "up"), (1_300, "up"), (1_500, "up"))
    assert judge(_reference(_ALL), [*near, *far, *signal]).state == "covered"
    assert judge(_reference(_ALL), [*near, *signal]).state == "unknown"
    assert judge(_reference(_ALL), [*near, *far, *_adapter((900, "down"))]).state == "outage"


def test_no_source_and_a_reversed_interval_prove_nothing():
    polls = _polls(900, 1_100, 1_300, 1_500)
    assert judge(_reference(()), polls).state == "unknown"
    for failed in ((), (900,), (1_100, 1_500)):
        polls = _polls(900, 1_100, 1_300, 1_500, failed=failed)
        assert judge(_reference(start=_END, end=_START), polls).state == "unknown"


def test_a_reference_survives_storage_and_says_how_far_past_its_interval_it_reads():
    reference = replace(_reference(_ALL, "presence_event"), observed_ms=_END + 500)
    assert CoverageReference.from_json(json.loads(json.dumps(reference.to_json()))) == reference
    assert reference.reads_to_ms == _END + _GAP
    assert replace(reference, observed_ms=_END + 50).reads_to_ms == _END + 50
    assert replace(reference, rule="silence").reads_to_ms == _END + 500
