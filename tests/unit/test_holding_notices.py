"""Who is told that something Nora holds changed: whoever may be shown it, given each changed row's
own inputs as the trigger publishes them; and a hidden change leaves a stream's frames as they were.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from nora.domain.acquaintances import Before
from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeFeed, ChangeKind, decode_change
from nora.domain.clearance import for_oneself
from nora.domain.lineage import RenderRoom, RoomFacts
from nora.memory.domain.holding_notices import HoldingsView, key_shown
from nora.memory.domain.member_scope import MemberScope
from nora.web.v1.changes import notice_frame
from tests.fakes import ManualClock
from tests.unit.test_live_change_streams import ORDERS, VISIBLE, _open, _sequence, _world

UNIT = "fixture-unit"
GROUP, OTHER, MINE, THEIRS = ("signal:group", "signal:other", "portal:ada", "portal:ben")


def _scope(
    *mine: str, direct: bool = True, shares: tuple[str, ...] = (), location: bool = False,
    before: Before | None = None,
) -> MemberScope:
    """Ada's, who is in `mine` of the unit's two groups with Ben; `shares` tell where they are."""
    rooms = tuple(
        RoomFacts("signal", frozenset({key.split(":")[1]}), UNIT,
                  frozenset({"ben", *(("ada",) if key in mine else ())}),
                  primary_id=key.split(":")[1], location=location) for key in (GROUP, OTHER))
    clearance = for_oneself(RenderRoom(
        RoomFacts("", frozenset(), UNIT, frozenset()), rooms=rooms, mode="on",
        circles=(frozenset(shares),), links=()), "ada", frozenset({MINE} if direct else ()))
    if before is not None:
        clearance = replace(clearance, before=before)
    return MemberScope(unit=UNIT, viewer_ids=frozenset({"ada"}), clearance=clearance,
                       known={room: room for room in (GROUP, OTHER)}, viewed=frozenset(mine))


SCOPE = _scope(GROUP)
COLLECTIONS = ("holdings", "threads")


def _row(room: str | None = GROUP, *, kind: str = "claim", part: str | None = "situation",
         exposure: str = "external", identities: tuple[str, ...] = (),
         lineage: Any = None) -> list[Any]:
    """One row's inputs as `nora_graph_notice_image` publishes them."""
    return [kind, part, exposure, room, list(identities), lineage if lineage is not None else []]


def _key(*rows: list[Any]) -> str:
    return json.dumps(list(rows))


def _change(*keys: str, kind: ChangeKind = ChangeKind.CONTENT_CHANGED) -> Change:
    return Change(ContractName.GRAPH, COLLECTIONS, (UNIT, *keys), kind)


SHOWN = {
    "a situation of a room they view": _key(_row()),
    "a fact about them": _key(_row(part="fact", identities=("ada",))),
    "an intention of a room they view": _key(_row(kind="intention", part=None)),
    "their own direct room's row": _key(_row(MINE)),
    "their own chat and a room they view": _key(_row(MINE, lineage=[["message", None, GROUP]])),
    "a post of the unit's": _key(_row(None, lineage=[["social", "ben", None]])),
    "what somebody played": _key(_row(None, lineage=[["play", "ben", None]])),
    "where they were themselves": _key(
        _row(None, exposure="location", lineage=[["presence", "ada", None]])),
    "a line and the row it leaves": _key(_row(kind="edge", part=None), _row()),
}
HIDDEN = {
    "a fact about somebody else": _key(_row(part="fact", identities=("ben",))),
    "a fact about them and somebody else": _key(_row(part="fact", identities=("ada", "ben"))),
    "another person's direct room": _key(_row(THEIRS)),
    "a room they do not view": _key(_row(OTHER)),
    "mixed rooms": _key(_row(lineage=[["message", "ada", GROUP], ["message", "ben", OTHER]])),
    "internal": _key(_row(exposure="internal")),
    "operator": _key(_row(exposure="operator")),
    "a lesson": _key(_row(part="lesson")),
    "a sighting, never sent": _key(_row(part="sighting", identities=("ada",))),
    "a grade, never sent": _key(_row(part="grade", identities=("ada",))),
    "where somebody was who does not tell": _key(
        _row(exposure="location", lineage=[["presence", "ben", GROUP]])),
    "what names no source": _key(_row(None)),
    "a room nobody listed": _key(_row("signal:unlisted")),
    "a line from a fact about somebody else": _key(
        _row(kind="edge", part=None), _row(part="fact", identities=("ben",))),
    "a line hidden itself": _key(_row(kind="edge", part=None, exposure="internal"), _row()),
    "words in place of an image": '["Generated words"]',
    "not a key": "not json",
    "an unknown kind": _key(_row(kind="messages")),
    "a list where the kind belongs": _key([["claim"], *_row()[1:]]),
    "an object where the part belongs": _key([_row()[0], {"part": "fact"}, *_row()[2:]]),
    "a list where the room belongs": _key([*_row()[:3], [GROUP], *_row()[4:]]),
    "a list where the exposure belongs": _key([*_row()[:2], ["external"], *_row()[3:]]),
    "nested identities": _key(_row(identities=(["ada"],))),  # type: ignore[arg-type]
    "a lineage that is a word": _key([*_row()[:5], "message"]),
    "nested past reading": "[" * 5000 + "]" * 5000,
}


@pytest.mark.parametrize("name", list(SHOWN))
def test_whoever_may_be_shown_a_row_is_told_of_it(name: str) -> None:
    assert key_shown(SCOPE, SHOWN[name])
    assert HoldingsView({UNIT: SCOPE}).sees(_change(SHOWN[name]))


@pytest.mark.parametrize("name", list(HIDDEN))
def test_whoever_may_not_be_shown_a_row_is_told_nothing(name: str) -> None:
    assert not key_shown(SCOPE, HIDDEN[name])
    view = HoldingsView({UNIT: SCOPE})
    assert not view.sees(_change(HIDDEN[name]))
    assert view.sees(_change(HIDDEN[name], SHOWN["a situation of a room they view"]))


def test_their_direct_room_shows_only_while_they_hold_direct_and_another_unit_nothing() -> None:
    mine = _change(SHOWN["their own direct room's row"])
    assert not HoldingsView({UNIT: _scope(GROUP, direct=False)}).sees(mine)
    other_unit = Change(ContractName.GRAPH, COLLECTIONS, ("another-unit", SHOWN[
        "a situation of a room they view"]))
    assert not HoldingsView({UNIT: SCOPE}).sees(other_unit)
    lines = Change(ContractName.GRAPH, ("messages",), ("ada",))
    assert not HoldingsView({UNIT: SCOPE}).sees(lines)


@pytest.mark.parametrize(("now", "lost", "gained"), [
    ({UNIT: SCOPE}, False, False),
    ({UNIT: _scope()}, True, False),
    ({}, True, False),
    ({UNIT: _scope(GROUP, direct=False)}, True, False),
    ({UNIT: replace(SCOPE, viewed=frozenset())}, True, False),
    ({UNIT: replace(SCOPE, clearance=_scope(OTHER).clearance)}, True, True),
    ({UNIT: replace(SCOPE, viewer_ids=frozenset())}, True, False),
    ({UNIT: _scope(GROUP, OTHER)}, False, True),
    ({UNIT: _scope(OTHER)}, True, True),
    ({UNIT: SCOPE, "another-unit": SCOPE}, False, True),
])
def test_less_reach_is_a_loss_and_more_is_a_gain(
    now: dict[str, MemberScope], lost: bool, gained: bool,
) -> None:
    earlier, later = HoldingsView({UNIT: SCOPE}), HoldingsView(now)
    assert (later.lost_since(earlier), later.gained_since(earlier)) == (lost, gained)


def test_a_loss_is_published_and_read_back_as_its_kind() -> None:
    payload = json.dumps({"contract": "graph", "collections": list(COLLECTIONS),
                          "scope": [UNIT, SHOWN["a fact about them"]], "kind": "access_changed"})
    assert decode_change(payload) == _change(SHOWN["a fact about them"],
                                             kind=ChangeKind.ACCESS_CHANGED)
    assert decode_change(payload.replace('"kind"', '"kinds"')) is None


@pytest.mark.parametrize("payload", [
    {"contract": "files", "collections": ["documents"], "scope": ["signal", "room"]},
    {"contract": "graph", "collections": ["messages"], "scope": ["ada"]},
])
def test_only_the_holdings_feed_publishes_a_loss(payload: dict[str, Any]) -> None:
    assert decode_change(json.dumps(payload)) is not None
    assert decode_change(json.dumps(payload | {"kind": "access_changed"})) is None


class _Counted:
    """Ada's scope at once, counting every question."""

    def __init__(self) -> None:
        self.asked = 0

    async def reach(self, _person_id: str) -> HoldingsView:
        self.asked += 1
        return HoldingsView({UNIT: SCOPE})


async def test_a_change_the_baseline_does_not_show_asks_nothing() -> None:
    world = await _world()
    audience = _Counted()
    world.hub.audiences[ChangeFeed.HOLDINGS] = audience
    task = await _open(world)
    opened = audience.asked
    for at, name in ((2.5, "a fact about somebody else"), (3.5, "another person's direct room"),
                     (4.5, "a list where the kind belongs")):
        await world.clock.advance_to(at)
        world.hub.received(_change(HIDDEN[name]))
    await world.clock.advance_to(9.0)
    assert audience.asked == opened and world.frames == []
    world.hub.received(_change(SHOWN["a fact about them"]))
    await world.clock.advance_to(11.0)
    assert audience.asked == opened + 1
    assert world.frames[-1][1].startswith(b"data: ") and not task.done()


class _SlowView:
    """The holdings audience: Ada's scope, at once when the stream opens, then after 3 s of the
    injected clock, slower than the grid."""

    def __init__(self, clock: ManualClock) -> None:
        self.clock, self.asked = clock, 0

    async def reach(self, _person_id: str) -> HoldingsView:
        self.asked += 1
        if self.asked > 1:
            await self.clock.sleep_until(self.clock.time() + 3.0)
        return HoldingsView({UNIT: SCOPE})


async def _frames(writes: list[tuple[float, Change]]) -> Any:
    world = await _world()
    world.hub.audiences[ChangeFeed.HOLDINGS] = _SlowView(world.clock)
    task = await _open(world)
    for at, change in writes:
        await world.clock.advance_to(at)
        world.hub.received(change)
    await world.clock.advance_to(101.0)
    assert task.done()
    return world.frames, world.closed_at


@pytest.mark.parametrize("order", list(ORDERS))
@pytest.mark.parametrize("hidden", ["another person's direct room", "mixed rooms"])
async def test_a_hidden_holdings_change_never_moves_a_visible_one(order: str, hidden: str) -> None:
    writes = _sequence(ORDERS[order], _change(HIDDEN[hidden]))
    control = await _frames([(at, c) for at, c in writes if c == VISIBLE])
    assert await _frames(writes) == control
    shown = await _frames(_sequence(ORDERS[order], _change(SHOWN["a fact about them"])))
    assert notice_frame(ContractName.GRAPH, "holdings", ChangeKind.CONTENT_CHANGED) in b"".join(
        frame for _, frame in shown[0])


def test_a_change_that_tells_of_the_viewer_before_they_joined_is_told_to_nobody_it_is_closed_to():
    told = _key(_row(lineage=[["message", None, GROUP], ["acquaintance", "entity:ada", None]]))
    joined = _scope(
        GROUP, before=Before(frozenset({"entity:ada"}), frozenset({"claim:note"})))
    assert key_shown(SCOPE, told) and not key_shown(joined, told)
    assert not key_shown(_scope(GROUP, before=Before(unread=True)), told)
    was, now = HoldingsView({UNIT: SCOPE}), HoldingsView({UNIT: joined})
    assert now.lost_since(was) and not was.lost_since(now), "their pages let go of it"
    assert was.gained_since(now), "and have it again when the link is taken back"
    for before in (Before(unread=True), Before(unread=True, lines_unread=True),
                   Before(records=frozenset({"claim:note"}))):
        less = HoldingsView({UNIT: _scope(GROUP, before=before)})
        assert less.lost_since(was) and not was.lost_since(less)
    failed = HoldingsView({UNIT: _scope(GROUP, before=Before(unread=True, lines_unread=True))})
    assert failed.lost_since(HoldingsView({UNIT: _scope(GROUP, before=Before(unread=True))}))


def test_who_tells_where_they_are_decides_who_hears_that_it_changed():
    ben_was = _change(_key(_row(None, exposure="location", lineage=[["presence", "ben", None]])))
    shared = HoldingsView({UNIT: _scope(GROUP, location=True, shares=("ben",))})
    kept = HoldingsView({UNIT: _scope(GROUP, location=True)})
    off = HoldingsView({UNIT: _scope(GROUP, shares=("ben",))})
    assert shared.sees(ben_was) and not kept.sees(ben_was) and not off.sees(ben_was)
    for less in (kept, off):
        assert less.lost_since(shared) and shared.gained_since(less)
        assert not shared.lost_since(less)


def test_a_change_of_a_post_whose_poster_lets_none_be_read_is_told_to_nobody():
    post = _change(SHOWN["a post of the unit's"])
    was, now = HoldingsView({UNIT: SCOPE}), HoldingsView({UNIT: SCOPE}, frozenset({"ben"}))
    assert was.sees(post) and not now.sees(post)
    assert now.sees(_change(SHOWN["a situation of a room they view"]))
    assert now.lost_since(was) and was.gained_since(now) and not was.lost_since(now)
