"""Which row anchors a thread, when a settled one is still a thread, and code's order."""

from datetime import UTC, datetime, timedelta
from typing import Any

from nora.memory.domain.query_engine import GraphRow
from nora.memory.domain.threads import (
    ThreadKey,
    is_anchor,
    is_listed,
    owed_at,
    parse_address,
    thread_address,
    waits_on,
    was_anchor,
)
from tests.builders import HONG_KONG

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)


def _intention(key: str, state: str = "open", **image: Any) -> GraphRow:
    ended = image.get("ended_at")
    return GraphRow("u", key, "intention", "intention", state, NOW, image=image,
                    asserted_at=NOW, ended_at=datetime.fromisoformat(ended) if ended else None)


def _situation(key: str, state: str = "live", sort: str | None = "plan") -> GraphRow:
    return GraphRow("u", key, "claim", "claim", state, NOW, part="situation", asserted_at=NOW,
                    image={"sort": sort}, valid_to=None if state == "live" else NOW)


def test_an_open_intention_serving_an_open_one_is_a_part_not_an_anchor():
    assert not is_anchor(_intention("child"), [_intention("parent")], [], NOW, zone=HONG_KONG)
    assert is_anchor(_intention("child"), [_intention("parent", "ended")], [], NOW, zone=HONG_KONG)
    assert is_anchor(_intention("child"), [], [], NOW, zone=HONG_KONG)


def test_only_a_situation_that_still_wants_something_is_an_anchor():
    assert is_anchor(_situation("s"), [], [], NOW, zone=HONG_KONG)
    assert not is_anchor(_situation("s", "retired"), [], [], NOW, zone=HONG_KONG)
    assert not is_anchor(_situation("s", sort="noticed"), [], [_intention("next")], NOW,
                         zone=HONG_KONG)
    # One without a sort is a matter only while an open intention rests on it.
    assert not is_anchor(_situation("s", sort=None), [], [_intention("next", "ended")], NOW,
                         zone=HONG_KONG)
    assert is_anchor(_situation("s", sort=None), [], [_intention("next")], NOW, zone=HONG_KONG)


def test_an_intention_is_listed_by_itself_only_without_a_matter_behind_it():
    step = _intention("step")
    assert not is_listed(step, [_situation("dinner")], [], {}, {}, NOW, zone=HONG_KONG)
    assert is_listed(step, [_situation("reels", sort="noticed")], [], {}, {}, NOW, zone=HONG_KONG)
    assert is_listed(step, [_situation("dinner", "retired")], [], {}, {}, NOW, zone=HONG_KONG)


def test_a_matter_is_listed_unless_it_hangs_under_an_open_one():
    names, dinner = _situation("names"), _situation("dinner")
    assert is_listed(dinner, [], [], {}, {}, NOW, zone=HONG_KONG)
    assert not is_listed(names, [], [dinner], {}, {}, NOW, zone=HONG_KONG)
    assert is_listed(names, [], [_situation("dinner", "retired")], {}, {}, NOW, zone=HONG_KONG)
    assert is_listed(names, [], [_situation("reels", sort="noticed")], {}, {}, NOW, zone=HONG_KONG)


def test_a_settled_row_is_a_thread_only_when_nothing_open_outlived_it():
    child = _intention("child", "ended", ended_at=NOW.isoformat())
    later = _intention("parent", "ended", ended_at=(NOW + timedelta(hours=1)).isoformat())
    earlier = _intention("parent", "ended", ended_at=(NOW - timedelta(hours=1)).isoformat())
    assert was_anchor(child, [])
    assert was_anchor(child, [earlier])
    assert not was_anchor(child, [later])
    assert not was_anchor(child, [_intention("parent")])
    assert not was_anchor(_intention("open"), [])
    assert was_anchor(_situation("s", "retired"), [])
    assert was_anchor(_situation("s", "retired", None), []), "an old address still answers"
    assert not was_anchor(_situation("s", "retired", "noticed"), [])


def test_owed_is_the_earliest_delivery_or_window_deadline_past_ones_included():
    trigger = {"kind": "time", "at": (NOW - timedelta(hours=2)).isoformat(), "zone": "UTC"}
    overdue = _intention("a", trigger=trigger)
    deadline = _intention("b", deadline=(NOW + timedelta(days=1)).isoformat())
    assert owed_at((overdue, deadline), NOW) == NOW - timedelta(hours=2)
    assert owed_at((deadline,), NOW) == NOW + timedelta(days=1)
    assert owed_at((_intention("c"),), NOW) is None


def test_waits_on_the_viewer_only_for_a_named_item_of_theirs():
    done = {"identity_id": "alice", "platform": "signal", "room": "group"}
    waiting = _intention("a", done_when_form="identity_event", done_when=done)
    assert waits_on((waiting,), frozenset({"alice"}))
    assert not waits_on((waiting,), frozenset({"bob"}))


def test_order_is_owed_then_waits_then_newest_change_then_address():
    soon = ThreadKey(NOW, False, NOW - timedelta(days=9), "z")
    later = ThreadKey(NOW + timedelta(hours=1), True, NOW, "a")
    waits = ThreadKey(None, True, NOW - timedelta(days=5), "y")
    newer = ThreadKey(None, False, NOW, "x")
    older_b = ThreadKey(None, False, NOW - timedelta(days=1), "b")
    older_c = ThreadKey(None, False, NOW - timedelta(days=1), "c")
    keys = [older_c, newer, waits, older_b, later, soon]
    assert sorted(keys, key=ThreadKey.sort) == [soon, later, waits, newer, older_b, older_c]
    assert ThreadKey.from_cursor(later.cursor()) == later


def test_an_address_holds_unit_and_anchor_and_refuses_anything_else():
    assert parse_address(thread_address("family", "intention:1")) == ("family", "intention:1")
    for bad in ("", "not-base64!", thread_address("family", ""),
                thread_address("family", "intention:\x001"), thread_address("fam\x00ily", "i"),
                thread_address(" family", "i"), thread_address("family", "i "),
                thread_address("family", "   ")):
        assert parse_address(bad) is None
