"""«What was said of them before» of `docs/design/cognition/acquaintances.md`, asked of the check
that every read passes. Carl is the one who joined Friends; Nora knew of him from the others."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from nora.agent.clearance import closed_lines
from nora.agent.lineage import section_permits
from nora.agent.room import RoomView
from nora.agent.toolkit.transcript import _read_window
from nora.domain.acquaintances import (
    AcquaintanceLink,
    LinksNotRead,
    LinksUnreadError,
    closed_to,
)
from nora.domain.clearance import before_in
from nora.domain.lineage import (
    ACQUAINTANCE,
    PORTAL,
    ROW,
    Lineage,
    LineageEntry,
    LiveRoom,
    RenderRoom,
    RoomFacts,
    message,
)
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.quote_window import QuoteWindow
from nora.memory.domain.retrieval import ReadingRoom
from nora.obs.metrics import Metrics
from nora.testing.records import FakeRecordStore
from tests.unit.test_who_may_know_what import (
    ALL,
    ANNA,
    ANNAS_OWN,
    BEFORE,
    BEN,
    CARL,
    DORA,
    FRIENDS,
    GAMES,
    THOSE_OF_GAMES,
    UNIT,
    A,
    F,
    G,
    _access,
    _asks,
    _from,
    _open_to,
    _shown,
)

KNOWN = "entity:the-carl-they-spoke-of"
CITED = "item:he-is-divorced"
NUMBER = "+85200000002"
IS_CARL = AcquaintanceLink(KNOWN, frozenset({CARL}), records=frozenset({CITED}),
                           messages=frozenset({7}))
IS_THE_NUMBER = replace(IS_CARL, persons=frozenset(), accounts=frozenset({("signal", NUMBER)}))
#: Whoever may be shown what comes from Friends, less Carl and the room he is in.
OTHERS = {"games", "anna"}


def _tells(*sources: LineageEntry, of: str | None = KNOWN) -> Lineage:
    return Lineage.of({ROW: [*sources, LineageEntry(ACQUAINTANCE, of)]})


NOTE = {"origin": F, "lineage": _tells(message(F))}


@pytest.mark.parametrize(("known", "readers"), [
    ({**NOTE, "source": "entity"}, OTHERS),
    (NOTE, OTHERS),
    ({"origin": F, "source": "messages", "record": CITED}, OTHERS),
    ({"lineage": _tells(message(F), message(G))}, OTHERS),
    ({"origin": F, "lineage": _from(F), "record": "claim:he-comes-to-dinner"}, ALL),
    ({"origin": F, "source": "messages", "record": "item:any-other"}, ALL),
    ({"origin": A, "lineage": _tells(message(A))}, ANNAS_OWN),
], ids=["that he was known of", "a note that tells of him", "a message it cites",
        "what was made from it", "a plan he is part of", "any other message",
        "what Anna told alone"])
async def test_the_table_of_the_design_holds(known: dict[str, Any], readers: set[str]) -> None:
    assert await _open_to(links=(IS_CARL,), **known) == readers


async def test_until_she_connects_them_nothing_is_closed() -> None:
    assert await _open_to(**NOTE) == ALL
    of_another = replace(IS_CARL, persons=frozenset({DORA}))
    assert await _open_to(links=(of_another,), **NOTE) == ALL


async def test_each_acquaintance_closes_by_its_own_link() -> None:
    other = {"origin": F, "lineage": _tells(message(F), of="entity:somebody-else")}
    assert await _open_to(links=(IS_CARL,), **other) == ALL
    both = _tells(message(F), LineageEntry(ACQUAINTANCE, "entity:somebody-else"))
    assert await _open_to(links=(IS_CARL,), origin=F, lineage=both) == OTHERS


async def test_he_is_the_same_under_every_id_he_had() -> None:
    of_anna = replace(IS_CARL, persons=frozenset({ANNA}))
    for chat in (ANNA, BEFORE):
        assert not await _asks(chat, links=(of_anna,), origin=A, lineage=_tells(message(A)))


async def test_whoever_is_there_now_closes_it_named_by_the_room_or_not() -> None:
    came = LiveRoom(frozenset({ANNA, BEN, CARL}))
    note = {"origin": G, "lineage": _tells(message(G))}
    assert await _open_to(links=(IS_CARL,), **note) == THOSE_OF_GAMES
    assert not await _asks(GAMES, links=(IS_CARL,), live=came, **note)
    left = LiveRoom(frozenset({ANNA, BEN}))
    assert not await _asks(FRIENDS, links=(IS_CARL,), live=left, **NOTE), "he may still look"


@pytest.mark.parametrize(("live", "closed"), [
    (LiveRoom(frozenset({ANNA, BEN}), 1, accounts=frozenset({NUMBER})), True),
    (LiveRoom(frozenset({ANNA, BEN}), 1, accounts=frozenset({"+85200000003"})), False),
    (LiveRoom(frozenset({ANNA, BEN})), False),
    (LiveRoom(frozenset({ANNA, BEN}), 1), True),
    (LiveRoom(frozenset({ANNA}), available=False), True),
    (LiveRoom(frozenset({ANNA}), degraded=True, accounts=frozenset()), True),
    (None, True),
], ids=["his account", "another account", "nobody unknown", "only counted", "not read",
        "read in part", "not asked"])
def test_an_account_nobody_registered_closes_what_she_connects_it_with(live, closed) -> None:
    here = RoomFacts("signal", frozenset({GAMES}), UNIT, frozenset({ANNA, BEN}), primary_id=GAMES)
    target = RenderRoom(here, rooms=(here,), live=live, links=(IS_THE_NUMBER,))
    assert (KNOWN in before_in(target).acquaintances) is closed
    elsewhere = replace(here, platform="discord")
    assert before_in(replace(target, room=elsewhere)).acquaintances == (
        frozenset({KNOWN}) if closed and (live is None or live.accounts is None or live.degraded)
        else frozenset()), "the same number on another platform is another account"


async def test_an_unregistered_account_closes_nothing_in_a_private_chat() -> None:
    assert await _asks(ANNA, links=(IS_THE_NUMBER,), **NOTE)


def test_where_anyone_may_look_everybody_she_knows_is_among_the_readers() -> None:
    here = RoomFacts("signal", frozenset({GAMES}), UNIT, None, primary_id=GAMES)
    target = RenderRoom(here, live=LiveRoom(frozenset({ANNA})), links=(IS_CARL, IS_THE_NUMBER))
    assert before_in(target).acquaintances == {KNOWN}


async def test_when_links_cannot_be_read_only_what_tells_of_somebody_is_closed() -> None:
    """Any line may be one that a closed note cites, so none is shown either."""
    assert await _open_to(links=None, **NOTE) == set()
    assert await _open_to(links=None, origin=F) == ALL
    for source in ("messages", "message_edit", "media_item", "graph_exchange"):
        assert await _open_to(links=None, origin=F, source=source, record="any") == set()


@pytest.mark.parametrize("live", [
    None, LiveRoom(frozenset({ANNA}), available=False), LiveRoom(frozenset({ANNA}), degraded=True),
], ids=["not asked", "not read", "read in part"])
def test_when_nobody_can_tell_who_is_there_he_may_be(live) -> None:
    here = RoomFacts("signal", frozenset({GAMES}), UNIT, frozenset({ANNA, BEN}), primary_id=GAMES)
    before = before_in(RenderRoom(here, rooms=(here,), live=live, links=(IS_CARL,)))
    assert before.acquaintances == {KNOWN} and before.messages == {7}


@pytest.mark.parametrize("lineage", [
    _tells(message(F), of=None), _tells(), _tells(of="entity:somebody-else")])
async def test_whom_a_row_tells_of_is_no_source(lineage: Lineage) -> None:
    """It closes a row to a reader and opens none: where that was said is told by the rest."""
    assert await _open_to(links=(IS_CARL,), lineage=lineage) == set()


async def test_nora_thinking_alone_uses_what_tells_of_him() -> None:
    target, scope, _ = await _access(links=(IS_CARL,)).authority(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), frozenset(), None)
    assert _shown(target, scope, **NOTE)
    assert _shown(target, scope, origin=F, record=CITED)


@pytest.mark.parametrize(("links", "people", "shown"), [
    ((IS_CARL,), {ANNA, BEN}, True), ((IS_CARL,), {ANNA, BEN, CARL}, False),
    ((), {ANNA, BEN, CARL}, True), (None, {ANNA, BEN}, False),
])
def test_what_is_about_to_be_sent_is_asked_the_same(links, people, shown) -> None:
    """The older check, which still decides before a promise is placed in a room."""
    here = RoomFacts("signal", frozenset({FRIENDS}), UNIT, frozenset(people), primary_id=FRIENDS)
    target = RenderRoom(here, rooms=(here,), live=LiveRoom(frozenset(people)), links=links)
    told = _tells(message(F))
    assert section_permits(told.section(ROW), target, origin=F) is shown
    assert section_permits(told.section(ROW), target, origin=None) is shown
    assert not section_permits(_tells().section(ROW), target, origin=None), "no source"
    assert section_permits([message(F)], target, origin=F)


def test_what_is_closed_is_that_of_every_link_that_fits_and_of_no_other() -> None:
    second = AcquaintanceLink("entity:two", frozenset({CARL}), records=frozenset({"item:two"}))
    third = AcquaintanceLink("entity:three", frozenset({BEN}), records=frozenset({"item:three"}))
    before = closed_to((IS_CARL, second, third), frozenset({CARL, ANNA}))
    assert before.acquaintances == {KNOWN, "entity:two"}
    assert before.records == {CITED, "item:two"} and before.messages == {7}


# ---- the talk of the room itself -------------------------------------------------------------


def _said(ts: int, body: str) -> NormalizedMessage:
    return NormalizedMessage("signal", FRIENDS, "group", "+85200000001", "Anna", ts, body, {})


async def _talk(*bodies: str) -> tuple[FakeRecordStore, dict[str, int]]:
    store = FakeRecordStore()
    return store, {body: await store.append(message=_said(ts, body))
                   for ts, body in enumerate(bodies)}


class _Here:
    """Who is in Friends, and how often that was asked."""

    def __init__(self, *people: str) -> None:
        self.asked, self.people = 0, people

    def __call__(self, platform: str, conversation_id: str) -> Any:
        self.asked += 1
        return self

    async def scope(self) -> RoomView:
        return RoomView(True, tuple(PersonRef(who, who.title()) for who in self.people), 0)


@pytest.mark.parametrize(("links", "shown", "asked"), [
    ((), ["first", "he is divorced", "third", "fourth"], 0),
    ((IS_CARL,), ["zero", "first", "third", "fourth"], 1),
], ids=["nobody is linked, so nobody is asked", "he is there"])
async def test_the_recent_lines_leave_it_out_and_are_as_many(links, shown, asked) -> None:
    store, ids = await _talk("zero", "first", "he is divorced", "third", "fourth")
    links = tuple(replace(link, messages=frozenset({ids["he is divorced"]})) for link in links)
    access, here = _access(links=links), _Here(ANNA, BEN, CARL)
    window = QuoteWindow(record_store=store, metrics=Metrics())
    window.closed = closed_lines(access.access, access._readers.lineage, here)  # type: ignore[arg-type]
    for read in (
        window.recent_for_window(conversation_id=FRIENDS, context_window=4, platform="signal",
                                 stage="fire_context"),
        window.recent_for_quote(conversation_id=FRIENDS, context_window=4, platform="signal",
                                stage="context", quote=None),
    ):
        assert [row.body for row in await read] == shown
    assert here.asked == 2 * asked


async def test_lines_are_left_out_wholly_when_nobody_can_tell_which_are_closed() -> None:
    store, _ = await _talk("one", "two")
    window = QuoteWindow(record_store=store, metrics=Metrics())

    async def down(platform: str, conversation_id: str) -> frozenset[int]:
        raise OSError("down")

    window.closed = down
    assert await window.recent_for_window(
        conversation_id=FRIENDS, context_window=4, platform="signal", stage="fire_context") == ()


async def test_which_lines_are_closed_is_not_answered_when_the_links_are_not_read() -> None:
    access = _access(links=None)
    closed = closed_lines(access.access, access._readers.lineage, _Here(ANNA))  # type: ignore[arg-type]
    with pytest.raises(LinksUnreadError):
        await closed("signal", FRIENDS)
    for links in (None, LinksNotRead()):
        with pytest.raises(LinksUnreadError):
            closed_to(links, frozenset({ANNA})).closed_lines()


async def test_a_web_chat_and_a_room_nobody_listed_are_asked_nothing() -> None:
    access, here = _access(links=(IS_CARL,)), _Here(CARL)
    closed = closed_lines(access.access, access._readers.lineage, here)  # type: ignore[arg-type]
    assert await closed(PORTAL, CARL) == await closed("signal", "unlisted") == frozenset()
    assert not here.asked


async def test_reading_back_leaves_it_out_and_still_says_that_there_is_more() -> None:
    store, ids = await _talk("zero", "first", "he is divorced", "third")
    closed = frozenset({ids["he is divorced"]})
    for asked, shown, older in ((2, ["first", "third"], True),
                                (3, ["zero", "first", "third"], False)):
        rows, more = await _read_window(
            store, conversation_id=FRIENDS, asked=asked, before_ts=None, closed=closed)
        assert [row.body for row in rows] == shown and more is older
