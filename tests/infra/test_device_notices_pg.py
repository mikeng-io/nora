"""Telling devices that Nora wrote, from the line's own transaction in Postgres to the ring: who is
told, who is not, and that no line is told twice (docs/design/web/chat.md «Notifications»)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.conversation import (
    DeviceNotices,
    DeviceSweep,
    DirectChangeAudience,
    SqlNotifiedDevices,
    SqlOpenPortals,
)
from nora.conversation.adapters import notified_devices
from nora.conversation.app.device_notices import WAITS_SECONDS
from nora.conversation.domain.notified_devices import LATE_SECONDS, TRIES
from nora.domain.spoken import spoken_envelope
from nora.infra.sql import record_insert
from nora.infra.sql.changes import publish
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE, PORTAL_OPEN
from nora.obs.metrics import Metrics
from tests.infra.test_portal_room_lines import MS, _group_rooms, _policy, _say
from tests.infra.test_portal_room_lines import scenario as scenario
from tests.infra.test_retrieval_scope import OTHER, PERSON, UNIT, Scenario

KEY = "fixture-public-key"
PHONE, LAPTOP = "https://push.example/phone", "https://push.example/laptop"


@dataclass
class _Push:
    """Answers each address as told, and remembers every ring. `meanwhile` happens during one."""

    answers: dict[str, str] = field(default_factory=dict)
    rung: list[str] = field(default_factory=list)
    meanwhile: Callable[[str], Awaitable[None]] | None = None

    async def ring(self, address: str) -> Any:
        self.rung.append(address)
        if self.meanwhile is not None:
            await self.meanwhile(address)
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

    async def _live(self, person: str) -> frozenset[str] | None:
        return self.live[person]

    def sender(self) -> DeviceNotices:
        """A sender as a Nora that has just started has it: it remembers nothing."""
        async def _soon(_seconds: float) -> None:
            await asyncio.sleep(0.01)

        access = IdentityAccess.for_files(self.scenario.persons, self.scenario.policy)
        return DeviceNotices(
            notices=self.store, push=self.push, live_sessions=self._live,
            audience=DirectChangeAudience(access, lambda: self.primary), public_key=KEY,
            metrics=self.metrics, sleep=_soon)

    async def sweep(self, *, stored: Any = None, live: Any = None) -> None:
        await DeviceSweep(
            stored=stored or self.store, live_sessions=live or self._live, public_key=KEY,
            metrics=self.metrics).sweep()

    async def add(self, session: str, address: str, *, person: str = OTHER,
                  key: str = KEY) -> UUID:
        done = await self.store.add(
            actor=person, operation_id=uuid4(), digest="0" * 64, session_id=session,
            address=address, label="fixture", public_key=key)
        return done.device

    async def writes(self, *, holder: str = OTHER, nora: bool = True,
                     notices: bool = True, raw: dict[str, Any] | None = None) -> None:
        self.lines += 1
        await _say(self.scenario, holder, "synthetic words", nora=nora, at_ms=MS + self.lines,
                   notices=notices, raw=raw)

    async def rings(self) -> list[str]:
        """What one pass of a fresh sender rings."""
        self.push.rung.clear()
        await asyncio.gather(*await self.sender().take_up())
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


async def test_a_line_seen_by_somebody_who_left_before_the_next_look_is_not_told(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    portals, connection = SqlOpenPortals(world.scenario.engine), uuid4()
    await world.writes()  # owed, and on the page once it is opened
    await portals.opened(connection, OTHER, seconds=60)
    await world.writes()
    await portals.closed(connection)
    assert await world.rings() == []
    await world.writes()
    assert await world.rings() == [PHONE]


async def test_a_portal_opened_after_the_line_settles_it(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    portals, connection = SqlOpenPortals(world.scenario.engine), uuid4()
    await portals.opened(connection, OTHER, seconds=60)
    assert await world.rings() == []
    await portals.closed(connection)
    assert await world.rings() == []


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
    await world.sweep()  # with no new line at all
    assert await world.held() == set()


async def test_nobody_is_rung_or_forgotten_while_sessions_or_access_cannot_be_asked(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    held, world.live[OTHER] = world.live[OTHER], None
    assert await world.rings() == []
    await world.sweep()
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


async def test_what_she_said_in_a_call_rings_no_device(world: _World) -> None:
    await world.add("s-phone", PHONE)
    await world.writes(raw=spoken_envelope("generated-call", 1))
    assert await world.rings() == []
    await world.writes()  # an answer in writing does, during the call too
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
    await world.sweep()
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
        await asyncio.gather(*await world.sender().take_up())
    said = "\n".join(record.getMessage() + str(record.exc_info) for record in caplog.records)
    assert "device notice failed: error=RuntimeError" in said
    assert OTHER not in said and PHONE not in said


async def test_what_a_dead_door_left_behind_goes_when_its_person_returns(world: _World) -> None:
    portals, now = SqlOpenPortals(world.scenario.engine), uuid4()
    await portals.opened(uuid4(), OTHER, seconds=-1)
    await portals.opened(now, OTHER, seconds=60)
    async with world.scenario.engine.connect() as conn:
        assert list(await conn.scalars(sa.select(PORTAL_OPEN.c.id))) == [now]


# --- one person, one device and one failure never hold up another ------------------------------


async def _until(met: Callable[[], bool]) -> None:
    for _ in range(2000):
        if met():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen in time")


async def test_a_push_service_that_hangs_for_one_person_delays_nobody_else(world: _World) -> None:
    world.scenario = replace(world.scenario, policy=_policy(
        *_group_rooms(PERSON, OTHER), direct=frozenset({OTHER, PERSON})))
    await world.add("s-phone", PHONE)
    await world.add("s-person", LAPTOP, person=PERSON)
    answered = asyncio.Event()

    async def _hangs(address: str) -> None:
        if address == PHONE:
            await answered.wait()

    world.push.meanwhile = _hangs
    await world.writes()
    loop = asyncio.create_task(world.sender().run())
    try:
        await _until(lambda: world.push.rung == [PHONE])
        await world.writes()  # they are being told already, so this one waits its turn
        await world.writes(holder=PERSON)
        await _until(lambda: LAPTOP in world.push.rung)
        assert world.push.rung == [PHONE, LAPTOP]
        answered.set()
        await _until(lambda: world.push.rung == [PHONE, LAPTOP, PHONE])
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)


@pytest.mark.parametrize("ends", ["session", "direct"])
async def test_who_may_be_told_is_asked_again_before_each_ring_and_not_only_the_first(
    world: _World, ends: str,
) -> None:
    await world.add("s-phone", PHONE)
    await world.add("s-laptop", LAPTOP)
    await world.writes()

    async def _ended(address: str) -> None:
        if ends == "direct":
            world.primary = None
        else:
            world.live[OTHER] = frozenset({"s-phone" if address == PHONE else "s-laptop"})

    world.push.meanwhile = _ended
    assert len(await world.rings()) == 1
    assert len(await world.held()) == (2 if ends == "direct" else 1)


async def test_one_failing_question_or_key_check_keeps_no_other_session_from_the_sweep(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await world.add("s-phone", PHONE)
    await world.add("s-person", LAPTOP, person=PERSON)
    asked: list[str] = []

    async def _first_fails(person: str) -> frozenset[str]:
        asked.append(person)
        if len(asked) == 1:
            raise RuntimeError("synthetic outage")
        return frozenset()

    async def _down(*_: Any) -> None:
        raise RuntimeError("synthetic outage")

    monkeypatch.setattr(SqlNotifiedDevices, "forget_other_keys", _down)
    await world.sweep(live=_first_fails)
    assert len(asked) == 2 and len(await world.held()) == 1


async def test_the_sweep_runs_once_while_notifications_are_off_and_goes_on_while_they_are_on(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    waited: list[float] = []

    async def _stop(seconds: float) -> None:
        waited.append(seconds)
        raise asyncio.CancelledError

    world.live[OTHER] = frozenset()
    off = DeviceSweep(stored=world.store, live_sessions=world._live, public_key=None,
                      metrics=world.metrics, sleep=_stop)
    await off.run()
    assert waited == [] and await world.held() == set()
    on = DeviceSweep(stored=world.store, live_sessions=world._live, public_key=KEY,
                     metrics=world.metrics, sleep=_stop)
    with pytest.raises(asyncio.CancelledError):
        await on.run()
    assert waited == [3600.0]


# --- what a line owes --------------------------------------------------------------------------


async def test_while_off_a_line_of_hers_asks_nothing_of_devices_or_portals(world: _World) -> None:
    await world.add("s-phone", PHONE)
    said: list[str] = []
    engine = world.scenario.engine.sync_engine

    def _hear(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        said.append(statement)

    sa.event.listen(engine, "before_cursor_execute", _hear)
    try:
        await world.writes(notices=False)
        assert said and not [s for s in said if "notified_device" in s or "portal_open" in s
                             or "SAVEPOINT" in s]
        await world.writes()
        assert [s for s in said if "UPDATE notified_device" in s]  # what is listened for
    finally:
        sa.event.remove(engine, "before_cursor_execute", _hear)


async def test_a_notice_that_cannot_be_owed_never_fails_her_line(
    world: _World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    await world.add("s-phone", PHONE)

    async def _broken(conn: Any, *_: Any) -> None:
        await conn.execute(sa.text("SELECT 1/0"))

    monkeypatch.setattr(record_insert, "_owe_notice", _broken)
    await world.writes()  # returns the stored row, or raises
    assert "device notice not owed" in caplog.text and OTHER not in caplog.text
    assert await world.rings() == []


async def test_a_line_from_more_than_an_hour_ago_is_dropped(world: _World) -> None:
    await world.add("s-phone", PHONE)
    for ago, rung in ((LATE_SECONDS + 1, []), (LATE_SECONDS - 60, [PHONE])):
        await world.writes()
        async with world.scenario.engine.begin() as conn:
            await conn.execute(sa.update(NOTIFIED_DEVICE).values(
                owed_at=NOTIFIED_DEVICE.c.owed_at - timedelta(seconds=ago)))
        assert await world.rings() == rung


async def test_a_line_written_after_the_look_is_not_settled_with_the_older_one(
    world: _World,
) -> None:
    await world.add("s-phone", PHONE)
    await world.writes()
    (owed,) = await world.store.owed(public_key=KEY, limit=9)
    await world.writes()
    await world.store.settle(owed)
    assert await world.rings() == [PHONE]


# --- the store ---------------------------------------------------------------------------------


async def test_an_address_renewed_while_the_old_one_was_rung_is_not_forgotten_with_it(
    world: _World,
) -> None:
    phone = await world.add("s-phone", PHONE)
    await world.writes()

    async def _renews(_address: str) -> None:
        await world.store.renew(
            actor=OTHER, operation_id=uuid4(), digest="0" * 64, session_id="s-phone",
            device=phone, address=LAPTOP, public_key=KEY)

    world.push.meanwhile, world.push.answers[PHONE] = _renews, "gone"
    assert await world.rings() == [PHONE]
    assert await world.held() == {phone}


async def test_nobody_renews_a_device_of_another_person_even_with_its_session(
    world: _World,
) -> None:
    phone = await world.add("s-phone", PHONE)
    done = await world.store.renew(
        actor=PERSON, operation_id=uuid4(), digest="0" * 64, session_id="s-phone", device=phone,
        address=LAPTOP, public_key=KEY)
    assert (done.outcome, done.reason) == ("rejected", "no_such_device")


@pytest.mark.parametrize("shared", ["address", "session", "operation"])
async def test_of_two_at_once_the_second_waits_and_breaks_no_constraint(
    world: _World, monkeypatch: pytest.MonkeyPatch, shared: str,
) -> None:
    held = await world.add("s-held", LAPTOP)
    first_wrote, let_go = asyncio.Event(), asyncio.Event()

    async def _stops_the_first(conn: Any, change: Any) -> None:
        if not first_wrote.is_set():
            first_wrote.set()
            await let_go.wait()
        await publish(conn, change)

    monkeypatch.setattr(notified_devices, "publish", _stops_the_first)
    if shared == "operation":
        asked = {"actor": OTHER, "operation_id": uuid4(), "digest": "0" * 64, "device": held}
        first, second = (world.store.remove(**asked) for _ in range(2))
    elif shared == "session":
        first, second = world.add("s-one", PHONE), world.add("s-one", PHONE + "-2")
    else:
        first, second = world.add("s-one", PHONE), world.add("s-two", PHONE)

    async def _waiting() -> int:
        async with world.scenario.engine.connect() as conn:
            return int(await conn.scalar(sa.text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock'")) or 0)

    one = asyncio.create_task(first)
    await asyncio.wait_for(first_wrote.wait(), 20)
    other = asyncio.create_task(second)
    for _ in range(400):  # until the database itself holds the second one back
        if await _waiting():
            break
        await asyncio.sleep(0.05)
    let_go.set()
    done = await asyncio.gather(one, other)
    assert done[0] == done[1]  # one device, or one record


async def test_a_nora_that_stops_waits_for_no_ring_under_way(world: _World) -> None:
    await world.add("s-phone", PHONE)
    never = asyncio.Event()

    async def _hangs(_address: str) -> None:
        await never.wait()

    world.push.meanwhile = _hangs
    await world.writes()
    loop = asyncio.create_task(world.sender().run())
    try:
        await _until(lambda: world.push.rung == [PHONE])
        loop.cancel()
        stopped, _ = await asyncio.wait({loop}, timeout=10)
        assert stopped == {loop}
    finally:
        never.set()
        await asyncio.gather(loop, return_exceptions=True)
