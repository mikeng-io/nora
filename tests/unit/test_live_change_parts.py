"""Each part of a change stream answers for itself: all are asked at once and share one question
about access, and one that cannot answer costs its own collections and nothing else."""

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import Any

import pytest

from nora.domain.api import ContractName
from nora.domain.changes import (
    MANAGEMENT_TOLD,
    ChangeFeed,
    ChangeKind,
    Told,
    management_notice,
)
from nora.domain.documents import document_change
from nora.domain.managed import Verdict
from nora.domain.management import Scope, ScopeKind
from nora.people import OwnChangeAudience, named_viewable_rooms, one_question, viewer_scopes
from nora.people.app.change_audiences import ReachView
from nora.web.v1.changes import KEEPALIVE, notice_frame
from tests.unit.test_live_change_streams import ROOM_A, TIMINGS, World, _open, _world

LOST = ChangeKind.ACCESS_CHANGED
CHECK = TIMINGS.check


@dataclass
class _Part:
    """An audience that answers after `delay` seconds of the injected clock, or not at all."""

    world: World
    delay: float = 0.0
    down: bool = False

    async def reach(self, person_id: str) -> ReachView | None:
        if self.delay:
            await self.world.clock.sleep_until(self.world.clock.time() + self.delay)
        return None if self.down else ReachView(told=frozenset({("person", person_id)}))


def _notices(world: World, at: float) -> bytes:
    return b"".join(frame for when, frame in world.frames if when == at and frame != KEEPALIVE)


PEOPLE_LOST = b"".join(notice_frame(ContractName.MANAGEMENT, name, LOST)
                       for name in ("identities", "rooms"))


async def test_a_part_that_cannot_be_checked_costs_only_its_own_collections() -> None:
    world = await _world()
    part = world.hub.audiences[ChangeFeed.PEOPLE] = _Part(world)
    task = await _open(world)
    part.down = True
    await world.clock.advance_to(CHECK)
    assert _notices(world, CHECK) == PEOPLE_LOST and not task.done()

    world.hub.received(document_change(ROOM_A, ("documents",)))
    world.hub.received(management_notice("identities", person="alice"))
    await world.clock.advance_to(CHECK + 1)
    assert _notices(world, CHECK + 1) == notice_frame(
        ContractName.FILES, "documents", ChangeKind.CONTENT_CHANGED)
    await world.clock.advance_to(2 * CHECK)
    assert _notices(world, 2 * CHECK) == b""  # still away, and that was said

    part.down = False
    await world.clock.advance_to(3 * CHECK)
    assert _notices(world, 3 * CHECK) == PEOPLE_LOST  # what is shown again is read anew
    await world.hub.shutdown()


async def test_a_stream_opens_without_a_part_and_says_so_at_once() -> None:
    world = await _world()
    world.hub.audiences[ChangeFeed.PEOPLE] = _Part(world, down=True)
    await _open(world)
    assert _notices(world, 0.0) == PEOPLE_LOST
    await world.hub.shutdown()


@pytest.mark.parametrize(("delay", "said"), [(3.0, b""), (TIMINGS.check_timeout + 1, PEOPLE_LOST)])
async def test_slow_parts_are_asked_at_once_and_one_too_slow_holds_up_no_other(
    delay: float, said: bytes,
) -> None:
    world = await _world()
    part = world.hub.audiences[ChangeFeed.PEOPLE] = _Part(world)
    task = await _open(world)
    part.delay, world.grants.delay = delay, 3.0  # one after another they would need too long
    await world.clock.advance_to(CHECK + TIMINGS.check_timeout + 1)
    assert not task.done()
    assert b"".join(frame for _, frame in world.frames if frame != KEEPALIVE) == said
    await world.hub.shutdown()


async def test_a_persons_own_lines_never_wait_for_the_question_the_others_share() -> None:
    world = await _world()
    world.hub.one_question = one_question
    lines = Scope(ScopeKind.UNIT, "family")

    class _Lines:
        """Asks access its one thing, as the audience of a person's own lines does."""

        async def reach(self, person_id: str) -> ReachView | None:
            found = await world.authority.check(scope=lines, person_id=person_id, permit="view")
            return ReachView(told=frozenset({(person_id,)})) if found.allowed or (
                found.verdict is Verdict.DENIED) else None

    world.hub.audiences |= {ChangeFeed.LINES: _Lines(), ChangeFeed.PEOPLE: _Part(world)}
    ask = world.grants.ask

    async def slow_for_many(questions: Any, registry: Any) -> Any:
        if len(questions) > 1:
            await world.clock.sleep_until(world.clock.time() + TIMINGS.check_timeout + 1)
        return await ask(questions, registry)

    task = await _open(world)
    world.grants.ask = slow_for_many  # type: ignore[method-assign]
    await world.clock.advance_to(CHECK + TIMINGS.check_timeout + 1)
    assert not task.done()
    told = b"".join(frame for _, frame in world.frames if frame != KEEPALIVE)
    assert b'"documents"' in told and b'"messages"' not in told
    await world.hub.shutdown()


async def test_every_part_of_a_check_shares_one_question_and_the_next_asks_anew() -> None:
    world = await _world()
    world.hub.one_question = one_question
    rooms = world.hub.audiences[ChangeFeed.FILES]
    scopes = functools.partial(
        viewer_scopes, topology=world.authority._topology, authority=world.authority)
    named = functools.partial(
        named_viewable_rooms, topology=world.authority._topology, authority=world.authority)

    class _Both:
        async def reach(self, person_id: str) -> ReachView:
            found: Any = (await scopes(person_id), await named(person_id))
            return ReachView(told=frozenset(found[1]), held=found[0].rooms)

    world.hub.audiences |= {ChangeFeed.PEOPLE: _Both(), ChangeFeed.HOLDINGS: _Both(),
                            ChangeFeed.OWN: OwnChangeAudience()}
    asked, ask = [], world.grants.ask

    async def counted(questions: Any, registry: Any) -> Any:
        asked.append(world.clock.time())
        return await ask(questions, registry)

    world.grants.ask = counted  # type: ignore[method-assign]
    await _open(world)
    await world.clock.advance_to(2 * CHECK)
    assert asked == [0.0, CHECK, 2 * CHECK]

    assert await rooms.reach("alice") is not None
    assert len(asked) == 4  # outside of a check, every question is its own
    await world.hub.shutdown()


async def test_what_only_its_holder_reads_is_told_while_access_is_away() -> None:
    world = await _world()
    world.hub.audiences[ChangeFeed.OWN] = OwnChangeAudience()
    await _open(world)
    world.grants.down = True
    for name in sorted(name for name, told in MANAGEMENT_TOLD.items() if told is Told.HOLDER):
        own = notice_frame(ContractName.MANAGEMENT, name, ChangeKind.CONTENT_CHANGED)
        for person, told in (("bob", b""), ("alice", own)):
            world.hub.received(management_notice(name, person=person))
            at = world.clock.time() + 1
            await world.clock.advance_to(at)
            assert _notices(world, at) == told, (name, person)
    await world.hub.shutdown()
