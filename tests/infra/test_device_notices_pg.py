"""Telling devices that Nora wrote, from the line's own transaction in Postgres to the ring: who is
told, who is not, and that no line is told twice (docs/design/web/chat.md «Notifications»)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.conversation import (
    DeviceNotices,
    DirectChangeAudience,
    SqlNotifiedDevices,
    SqlOpenPortals,
)
from nora.conversation.app.device_notices import WAITS_SECONDS
from nora.conversation.domain.notified_devices import TRIES
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE, PORTAL_OPEN
from nora.obs.metrics import Metrics
from tests.infra.test_portal_room_lines import MS, _say
from tests.infra.test_portal_room_lines import scenario as scenario
from tests.infra.test_retrieval_scope import OTHER, PERSON, UNIT, Scenario

KEY = "fixture-public-key"
PHONE, LAPTOP = "https://push.example/phone", "https://push.example/laptop"


@dataclass
class _Push:
    """Answers each address as told, and remembers every ring."""

    answers: dict[str, str] = field(default_factory=dict)
    rung: list[str] = field(default_factory=list)

    async def ring(self, address: str) -> Any:
        self.rung.append(address)
        return self.answers.get(address, "told")


@dataclass
class _World:
    scenario: Scenario
    push: _Push = field(default_factory=_Push)
    live: dict[str, frozenset[str] | None] = field(
        default_factory=lambda: {OTHER: frozenset({"s-phone", "s-laptop"}),
                                 PERSON: frozenset({"s-person"})})
    primary: str | None = UNIT
    metrics: Metrics = field(default_factory=Metrics)
    lines: int = 0

    @property
    def store(self) -> SqlNotifiedDevices:
        return SqlNotifiedDevices(self.scenario.engine)

    def sender(self, key: str = KEY) -> DeviceNotices:
        """A sender as a Nora that has just started has it: it remembers nothing."""
        async def _live(person: str) -> frozenset[str] | None:
            return self.live[person]

        access = IdentityAccess.for_files(self.scenario.persons, self.scenario.policy)
        return DeviceNotices(
            notices=self.store, push=self.push, live_sessions=_live,
            audience=DirectChangeAudience(access, lambda: self.primary), public_key=key,
            metrics=self.metrics)

    async def add(self, session: str, address: str, *, person: str = OTHER,
                  key: str = KEY) -> UUID:
        done = await self.store.add(
            actor=person, operation_id=uuid4(), digest="0" * 64, session_id=session,
            address=address, label="fixture", public_key=key)
        return done.device

    async def writes(self, *, holder: str = OTHER, nora: bool = True) -> None:
        self.lines += 1
        await _say(self.scenario, holder, "synthetic words", nora=nora, at_ms=MS + self.lines)

    async def rings(self) -> list[str]:
        """What one pass of a fresh sender rings."""
        self.push.rung.clear()
        await self.sender().once()
        return sorted(self.push.rung)

    async def wait_over(self) -> None:
        async with self.scenario.engine.begin() as conn:
            await conn.execute(sa.update(NOTIFIED_DEVICE).values(
                due_at=NOTIFIED_DEVICE.c.due_at - timedelta(seconds=max(WAITS_SECONDS))))

    async def held(self) -> set[UUID]:
        async with self.scenario.engine.connect() as conn:
            return set(await conn.scalars(sa.select(NOTIFIED_DEVICE.c.id)))


@pytest.fixture
async def world(scenario: Scenario) -> AsyncIterator[_World]:
    yield _World(scenario)


async def test_her_line_rings_both_devices_once_and_a_persons_own_line_none(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.add("s-laptop", LAPTOP)
    await world.writes(nora=False)
    assert await world.rings() == []
    await world.writes()
    assert await world.rings() == [LAPTOP, PHONE]
    assert await world.rings() == []
    await world.writes()
    await world.writes()
    assert await world.rings() == [LAPTOP, PHONE]  # two lines before one look are one notice


async def test_a_removed_device_is_not_rung_and_the_other_still_is(world: _World) -> None:
    phone = await world.add("s-phone", PHONE)
    await world.add("s-laptop", LAPTOP)
    await world.writes()  # owed before it is removed
    done = await world.store.remove(
        actor=OTHER, operation_id=uuid4(), digest="0" * 64, device=phone)
    assert done.outcome == "complete"
    assert await world.rings() == [LAPTOP]


async def test_a_registration_the_service_ended_is_forgotten(world: _World) -> None:
    phone, laptop = await world.add("s-phone", PHONE), await world.add("s-laptop", LAPTOP)
    world.push.answers[PHONE] = "gone"
    await world.writes()
    assert await world.rings() == [LAPTOP, PHONE]
    assert phone not in await world.held() and laptop in await world.held()


async def test_an_open_portal_is_not_rung_for_a_line_it_shows_even_later(world: _World) -> None:
    await world.add("s-phone", PHONE)
    portals, connection = SqlOpenPortals(world.scenario.engine), uuid4()
    await portals.opened(connection, OTHER, seconds=60)
    await world.writes()
    assert await world.rings() == []
    await portals.closed(connection)
    assert await world.rings() == []
    await world.writes()
    assert await world.rings() == [PHONE]


async def test_a_portal_whose_door_died_stops_counting_and_another_persons_never_did(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    portals = SqlOpenPortals(world.scenario.engine)
    await portals.opened(uuid4(), OTHER, seconds=-1)
    await portals.opened(uuid4(), PERSON, seconds=60)
    await world.writes()
    assert await world.rings() == [PHONE]


async def test_a_portal_opened_between_the_look_and_the_ring_stops_the_ring(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    (owed,) = await world.store.owed(public_key=KEY, limit=9)
    await SqlOpenPortals(world.scenario.engine).opened(uuid4(), OTHER, seconds=60)
    assert owed.looking is False and await world.store.claim(owed) is False


async def test_a_nora_that_restarts_after_the_line_still_rings_and_only_once(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    first = world.sender()  # stopped before its first pass
    del first
    assert await world.rings() == [PHONE]
    assert await world.rings() == []


async def test_a_try_a_dead_nora_had_taken_is_not_made_again(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    (owed,) = await world.store.owed(public_key=KEY, limit=9)
    assert await world.store.claim(owed)
    assert await world.store.claim(owed) is False  # nor by a second sender at the same time
    await world.wait_over()
    assert await world.rings() == []
    await world.writes()
    assert await world.rings() == [PHONE]


async def test_a_service_that_is_away_is_tried_a_few_times_and_no_more(world: _World) -> None:
    await world.add("s-phone", PHONE)
    world.push.answers[PHONE] = "away"
    await world.writes()
    rung = 0
    for _ in range(TRIES + 2):
        rung += len(await world.rings())
        assert await world.rings() == []  # it is left alone until its wait is over
        await world.wait_over()
    assert rung == TRIES


@pytest.mark.parametrize("sent", ["uncertain", "refused"])
async def test_a_notice_that_may_have_arrived_or_was_refused_is_not_repeated(
    world: _World, sent: str,
) -> None:
    await world.add("s-phone", PHONE)
    world.push.answers[PHONE] = sent
    await world.writes()
    assert await world.rings() == [PHONE]
    await world.wait_over()
    assert await world.rings() == []
    assert len(await world.held()) == 1


async def test_a_line_written_while_a_ring_is_under_way_stays_owed(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    (owed,) = await world.store.owed(public_key=KEY, limit=9)
    assert await world.store.claim(owed)
    await world.writes()
    await world.store.told(owed)
    assert await world.rings() == [PHONE]


async def test_the_device_of_an_ended_session_is_never_rung_and_is_forgotten(
    world: _World,
) -> None:
    phone, laptop = await world.add("s-phone", PHONE), await world.add("s-laptop", LAPTOP)
    world.live[OTHER] = frozenset({"s-laptop"})
    await world.writes()
    assert await world.rings() == [LAPTOP]
    assert await world.held() == {laptop} and phone != laptop
    world.live[OTHER] = frozenset()
    await world.sender().sweep()  # with no new line at all
    assert await world.held() == set()


async def test_nobody_is_rung_or_forgotten_while_sessions_or_access_cannot_be_asked(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    held, world.live[OTHER] = world.live[OTHER], None
    assert await world.rings() == []
    await world.sender().sweep()
    assert len(await world.held()) == 1
    world.live[OTHER] = held
    assert await world.rings() == [PHONE]


async def test_somebody_who_may_no_longer_talk_with_her_is_not_told(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    world.primary = None  # `direct` is allowed nowhere
    assert await world.rings() == []
    world.primary = UNIT
    assert await world.rings() == []  # and what was settled does not come back
    await world.writes()
    assert await world.rings() == [PHONE]


async def test_only_the_room_holders_devices_are_owed_a_line(world: _World) -> None:
    await world.add("s-person", LAPTOP, person=PERSON)
    await world.add("s-phone", PHONE)
    await world.writes()
    assert await world.rings() == [PHONE]


async def test_a_device_registered_for_a_replaced_key_is_not_rung_and_is_forgotten(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE, key="fixture-old-key")
    laptop = await world.add("s-laptop", LAPTOP)
    await world.writes()
    assert await world.rings() == [LAPTOP]
    await world.sender().sweep()
    assert await world.held() == {laptop}


async def test_a_browser_that_changes_hands_belongs_to_whoever_added_it_last(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    mine = await world.add("s-person", PHONE, person=PERSON)
    assert await world.held() == {mine}
    await world.writes()
    assert await world.rings() == []


async def test_a_failure_says_neither_who_nor_where(
    world: _World, caplog: pytest.LogCaptureFixture,
) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()

    async def _broken(address: str) -> Any:
        raise RuntimeError(f"synthetic failure at {address} of {OTHER}")

    world.push.ring = _broken  # type: ignore[method-assign]
    with caplog.at_level(logging.DEBUG):
        await world.sender().once()
    said = "\n".join(record.getMessage() + str(record.exc_info) for record in caplog.records)
    assert "device notice failed: error=RuntimeError" in said
    assert OTHER not in said and PHONE not in said


async def test_what_a_dead_door_left_behind_goes_when_its_person_returns(world: _World) -> None:
    portals, now = SqlOpenPortals(world.scenario.engine), uuid4()
    await portals.opened(uuid4(), OTHER, seconds=-1)
    await portals.opened(now, OTHER, seconds=60)
    async with world.scenario.engine.connect() as conn:
        assert list(await conn.scalars(sa.select(PORTAL_OPEN.c.id))) == [now]
