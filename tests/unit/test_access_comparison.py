"""The comparison of two grant stores: what counts as a difference, and what does not."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from nora.domain.access_contract import ANYONE, Action, Identity, ResourceKind
from nora.domain.resource_registry import INSTANCE
from nora.people import Comparison, Everybody, compare_access
from nora.testing.access_conformance import (
    ID_A,
    ID_B,
    R2,
    TREE,
    R,
    RegistryDescription,
    S,
    U,
    allow,
    deny,
)
from nora.testing.grant_store import FakeGrantStore

HELD = (allow(ID_A, Action.SPEAK, U), deny(ID_A, Action.SPEAK, S), allow(ID_B, Action.DIRECT, U),
        allow(ANYONE, Action.VIEW, R), allow(ID_B, Action.MANAGE_ROOMS, INSTANCE))


@pytest.fixture(autouse=True)
def without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nora.people.app.access_comparison._PAUSE_SECONDS", 0)


class _Changing(FakeGrantStore):
    """Holds what is `next` from the second time that everything was asked."""

    def __init__(self, then) -> None:
        super().__init__()
        self._then, self.asked = then, 0

    async def ask(self, questions, registry):
        self.asked += 1
        if self.asked == 6:  # two people, nobody, somebody unknown, all of them, and what is left
            await self.rebuild(registry, self._then)
        return await super().ask(questions, registry)


class _Ending(RegistryDescription):
    """Lists everything once, and from then on no room."""

    def registered(self):
        held = super().registered()
        for one in held:
            if one.address.kind is ResourceKind.GROUP_ROOM:
                self._index.pop(one.address, None)
        return held


async def _compare(
    record: FakeGrantStore, published: FakeGrantStore,
    suspended: Mapping[str, bool] | None = None, registry: RegistryDescription = TREE,
    former: frozenset[str] = frozenset(),
) -> Comparison:
    people = {ID_A.id: False, ID_B.id: False} if suspended is None else suspended

    async def everybody() -> Everybody:
        return Everybody(people, former)

    return await compare_access(record, published, registry, everybody)


async def _store(*held, store: FakeGrantStore | None = None) -> FakeGrantStore:
    store = store or FakeGrantStore()
    await store.rebuild(TREE, held)
    return store


async def test_all_is_asked_and_two_that_agree_show_no_difference() -> None:
    found = await _compare(await _store(*HELD), await _store(*HELD))
    assert (found.people, found.differing, found.unread) == (2, 0, 0)
    rooms = len(TREE.registered())
    assert found.resources == rooms
    asked = sum(tally.allowed + tally.denied for tally in found.by.values())
    assert asked == 4 * rooms * len(Action)
    assert found.by[Action.VIEW, ResourceKind.DIRECT_ROOM].allowed == 1


async def test_each_way_to_differ_is_counted_where_it_is() -> None:
    record = await _store(*HELD, allow(ID_A, Action.VIEW, S))
    published = await _store(*HELD, allow(ID_B, Action.MANAGE_GRANTS, R))
    found = await _compare(record, published)
    differing = {key: (one.only_record_allows, one.only_published_allows)
                 for key, one in found.by.items() if one.differing}
    assert differing == {
        (Action.VIEW, ResourceKind.SPACE): (1, 0),
        (Action.MANAGE_GRANTS, ResourceKind.GROUP_ROOM): (0, 1)}


async def test_a_change_that_was_being_published_is_no_difference() -> None:
    now = (*HELD, allow(ID_A, Action.VIEW, S))
    published = await _store(*HELD, store=_Changing(now))
    found = await _compare(await _store(*now), published)
    assert found.differing == 0 and published.asked == 6


async def test_a_listing_that_ends_meanwhile_hides_no_difference() -> None:
    """A room that is no longer listed is denied by both, which is no agreement."""
    record = await _store(*HELD, allow(ID_A, Action.VIEW, R2))
    found = await _compare(record, await _store(*HELD), registry=_Ending(TREE.resources, U))
    assert found.by[Action.VIEW, ResourceKind.GROUP_ROOM].only_record_allows == 1


async def test_no_answer_is_neither_alike_nor_a_difference() -> None:
    record, published = await _store(*HELD), await _store(*HELD)
    published.down = True
    found = await _compare(record, published)
    assert found.differing == 0 and found.unread > 0
    assert not any(tally.allowed for tally in found.by.values())


async def test_a_record_that_misses_a_suspension_is_found() -> None:
    """The grants are told who is suspended, the record is not: the fake one misses it."""
    found = await _compare(
        await _store(*HELD), await _store(*HELD), {ID_A.id: True, ID_B.id: False})
    assert found.by[Action.SPEAK, ResourceKind.UNIT].only_record_allows == 1


async def test_somebody_unknown_is_asked_about_too() -> None:
    found = await _compare(
        await _store(allow(ANYONE, Action.SPEAK, R)), await _store(), {})
    # Nobody and somebody unknown: there is no one else.
    assert found.by[Action.SPEAK, ResourceKind.GROUP_ROOM].only_record_allows == 2


async def test_what_the_grants_still_hold_of_a_former_id_is_found() -> None:
    former = frozenset({"id-former"})
    left = allow(Identity("id-former"), Action.MANAGE_ROOMS, S)
    found = await _compare(await _store(*HELD), await _store(*HELD, left), former=former)
    assert (found.people, found.former) == (2, 1)
    differing = {key: one.only_published_allows for key, one in found.by.items() if one.differing}
    # The server and its one room; nothing of the rooms that anyone may look at.
    assert differing == {(Action.MANAGE_ROOMS, ResourceKind.SPACE): 1,
                         (Action.MANAGE_ROOMS, ResourceKind.GROUP_ROOM): 1}
    assert (await _compare(await _store(*HELD), await _store(*HELD), former=former)).differing == 0


class _Mixing(FakeGrantStore):
    """Gives everybody in one call the answer of the first who asks."""

    async def ask(self, questions, registry):
        first = {(one.action, one.resource): one for one in reversed(questions)}
        return await super().ask([first[one.action, one.resource] for one in questions], registry)


async def test_answers_that_go_to_the_wrong_one_of_several_are_found() -> None:
    record = _Mixing()
    await record.rebuild(TREE, HELD)
    found = await _compare(record, await _store(*HELD))
    assert {action for (action, _), one in found.by.items() if one.differing} == {
        Action.SPEAK, Action.DIRECT}
