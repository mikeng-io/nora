"""What a watch read records: the record-diff rule and the disposition of its stimulus."""

from hashlib import sha256

import pytest

from nora.domain.graph_stimuli import WATCH_TRIGGERED, EmissionPolicy
from nora.memory.app.watches import WHOLE, WatchRecord, diff


def _post(key: str, author: str = "fixture_account") -> WatchRecord:
    return WatchRecord(key, {"kind": "post", "author": author})


def _keys(changes) -> list[str | None]:
    return [change.key for change in changes]


def test_a_records_first_read_sets_the_baseline_and_records_nothing():
    state, changes = diff((_post("1"), _post("2")), None)
    assert changes == ()
    assert set(state) == {WHOLE, "1", "2"}


def test_a_read_records_only_records_new_or_changed_against_their_own_key():
    seen: dict[str, str] = {}

    def read(*records: WatchRecord) -> list[str | None]:
        state, changes = diff(records, seen or None)
        seen.update(state)  # as the store keeps it: a key that drops out stays
        return _keys(changes)

    assert read(_post("1"), _post("2")) == []
    assert read(_post("1"), _post("2"), _post("3")) == ["3"]
    assert read(_post("1", author="renamed"), _post("2"), _post("3")) == ["1"]
    # A post that scrolls out of the latest read and back, unchanged, is no news.
    assert read(_post("2")) == []
    assert read(_post("1", author="renamed"), _post("2")) == []
    (change,) = diff((_post("4"),), seen)[1]
    assert (change.key, change.record) == ("4", {"kind": "post", "author": "fixture_account"})


def test_a_first_read_that_lists_nothing_still_sets_a_baseline():
    state, changes = diff((), None)
    assert (state, changes) == ({WHOLE: state[WHOLE]}, ())
    _, changes = diff((_post("1"),), state)
    assert _keys(changes) == ["1"]


def test_text_is_compared_as_a_whole_with_no_record():
    state, changes = diff("first", None)
    assert (state, changes) == ({WHOLE: sha256(b"first").hexdigest()}, ())
    assert diff("first", state)[1] == ()
    (change,) = diff("second", state)[1]
    assert (change.key, change.record, change.digest) == (
        None, None, sha256(b"second").hexdigest(),
    )


@pytest.mark.parametrize("fields", [{}, {"kind": "post", "nested": {"a": 1}}])
def test_a_record_names_its_kind_and_holds_only_flat_scalars(fields):
    with pytest.raises(ValueError):
        WatchRecord("1", fields)


def test_a_watch_result_for_a_triggered_intention_only_rides_along():
    emission = EmissionPolicy({"watch_result": {WATCH_TRIGGERED: "ordinary"}})
    assert emission.disposition("watch_result", None, WATCH_TRIGGERED) == "ride_along"
    assert EmissionPolicy().disposition("watch_result") == "ordinary"
