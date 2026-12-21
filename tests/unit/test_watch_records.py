"""What a watch read records: the record-diff rule, the X post record and the check admission
runs on a social account."""

from hashlib import sha256

import pytest

from nora.domain.graph_stimuli import WATCH_TRIGGERED, EmissionPolicy
from nora.memory.adapters.watch_page import SOCIAL_NETWORKS, account_check, social_account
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


def test_an_x_post_is_a_record_of_what_it_is_never_its_counts():
    record = SOCIAL_NETWORKS["x"].record({
        "id": "fixture-post-1", "author": "fixture_account", "text": "a post",
        "likes": 4, "retweets": 1, "has_media": True,
        "created_at": "2026-08-29T19:16:18Z",
        "url": "https://x.com/fixture_account/status/fixture-post-1",
    })
    assert record == WatchRecord("fixture-post-1", {
        "kind": "post", "has_media": True, "author": "fixture_account",
        "url": "https://x.com/fixture_account/status/fixture-post-1",
        "posted_at": "2026-08-29T19:16:18Z",
    })
    assert SOCIAL_NETWORKS["x"].record({"author": "no id"}) is None


@pytest.mark.parametrize("value", ["fixture_account", "x:", "x:has space", "mastodon:fixture"])
def test_an_account_no_listed_network_reads_is_unpollable(value):
    assert social_account(value) is None
    assert account_check(lambda _n, _h: False)(value) == "unpollable_watch_target"


def test_an_account_the_social_stream_records_for_a_member_is_not_watched_twice():
    recorded = {name: network.__class__(**{
        **{f: getattr(network, f) for f in network.__slots__}, "recorded": True,
    }) for name, network in SOCIAL_NETWORKS.items()}
    member = account_check(lambda network, handle: (network, handle) == ("x", "member_account"),
                           recorded)
    assert member("x:member_account") == "already_recorded"
    assert member("x:outside_account") is None
    # X is not in the stream: a member's X account is watched like anyone's.
    assert account_check(lambda _n, _h: True)("x:member_account") is None


def test_a_watch_result_for_a_triggered_intention_only_rides_along():
    emission = EmissionPolicy({"watch_result": {WATCH_TRIGGERED: "ordinary"}})
    assert emission.disposition("watch_result", None, WATCH_TRIGGERED) == "ride_along"
    assert EmissionPolicy().disposition("watch_result") == "ordinary"
