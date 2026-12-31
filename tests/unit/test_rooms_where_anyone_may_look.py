"""The people of a room where anyone may look are every identity Nora knows, but whoever is shut out
of it. Who that is comes from the one read of the rooms' people: ten are in Games."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import LiveRoom
from nora.domain.managed import (
    AccessQuestion,
    CheckResult,
    PersonLifecycle,
    check_denied,
    check_unavailable,
    split_room_scope_id,
)
from nora.domain.models import PersonRef
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.managed_member_access import RoomViews, managed_member_access

UNIT, GAMES, PLAZA = "unit", "games", "plaza"
TEN = tuple(f"person-{n}" for n in range(10))
LAST = TEN[-1]
P = f"signal:{PLAZA}"


class _Views(RoomViews):
    """Counts what is asked; `apart` answers for one person at the open room."""

    def __init__(self, policy: Policy, apart: CheckResult | None) -> None:
        super().__init__(policy)
        self._apart = apart
        self.asked: list[tuple[AccessQuestion, ...]] = []

    async def check_many(self, questions: Sequence[AccessQuestion]) -> tuple[CheckResult, ...]:
        self.asked.append(tuple(questions))
        return await super().check_many(questions)

    def _check(self, question: AccessQuestion) -> CheckResult:
        there = split_room_scope_id(question.scope.id)[1] == PLAZA
        if self._apart is not None and there and question.person_id == LAST:
            return self._apart
        return super()._check(question)


def _world(*, opened: bool = True, apart: CheckResult | None = None) -> tuple[Any, _Views, Readers]:
    rooms = tuple(
        Conversation("signal", frozenset({key}),
                     None if opened and key == PLAZA else frozenset(TEN),
                     primary_id=key, unit=UNIT)
        for key in (GAMES, PLAZA))
    policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms}, _primary=UNIT,
                    dm_persons=frozenset(TEN))
    persons = Persons({who: PersonRef(who, who.title()) for who in TEN},
                      {("signal", f"account-of-{who}"): who for who in TEN})
    bindings, access = managed_member_access(persons, policy=policy)
    views = _Views(policy, apart)
    access._authority = views
    return bindings, views, Readers(access, LineagePolicy.from_policy(policy, access=access))


async def _in_games(readers: Readers) -> Any:
    _, clearance = await readers.clearance_for("signal", GAMES, LiveRoom(frozenset(TEN)))
    return clearance


async def test_who_may_look_there_is_no_question_more_for_a_room_of_ten() -> None:
    asked = {}
    for opened in (True, False):
        _, views, readers = _world(opened=opened)
        assert P in (await _in_games(readers)).rooms
        asked[opened] = views.asked
    assert asked[True] == asked[False]
    # One read: of two rooms, whether anyone may look and whether each of ten may.
    assert [len(questions) for questions in asked[True]] == [2 * (1 + 10)]


@pytest.mark.parametrize(("apart", "unread"), [
    (check_denied(), False), (check_unavailable("store-down"), True)])
async def test_whoever_is_shut_out_hears_nothing_of_it_nor_does_a_room_they_are_in(
    apart, unread,
) -> None:
    _, _, readers = _world(apart=apart)
    here = await _in_games(readers)
    _, theirs = await readers.clearance_of(LAST, UNIT)
    _, another = await readers.clearance_of(TEN[0], UNIT)
    assert P not in here.rooms and P not in theirs.rooms
    assert (P in another.rooms) is not unread, "nobody could look who may"
    assert {here.unread, theirs.unread, another.unread} == {unread}
    without = LiveRoom(frozenset(TEN[:-1]))
    _, clearance = await readers.clearance_for("signal", GAMES, without)
    assert P not in clearance.rooms, "they may still look at Games"


async def test_a_suspended_identity_is_nobody_to_whom_such_a_room_is_open() -> None:
    bindings, _, readers = _world()
    assert P in (await _in_games(readers)).rooms
    bindings.people[LAST] = replace(bindings.people[LAST], lifecycle=PersonLifecycle.SUSPENDED)
    assert P not in (await _in_games(readers)).rooms
