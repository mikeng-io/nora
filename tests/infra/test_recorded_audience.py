"""The audience presence is read through is recorded, and read back as of τ.

A roster read is appended to `room_roster` only when its membership or its
members' names change, an unreadable read is recorded as unreadable, and `audience_at` answers the
location setting, roster and circles in effect at τ from those rows and the
recorded config loads, or `unavailable` before any record.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.audience import RecordedRosterAt, RecordingRoster, audience_at
from nora.domain.ports import Roster
from nora.infra.sql import create_sql_engine
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.obs.metrics import Metrics
from nora.testing.fakes import FakeRosterSource

pytestmark = pytest.mark.asyncio

ROOM = "room-1"
MILES = frozenset({"+85200000001", "aci-miles"})
ADA = frozenset({"+85200000002"})
T1 = datetime(2026, 12, 1, 12, tzinfo=UTC)
T2 = T1 + timedelta(hours=1)

IDENTITY = """
[persons.miles]
name = "Miles"
[[persons.miles.signal]]
phone = "+85200000001"
[[persons.miles.life360]]
member_id = "member-miles"
circle_id = "circle-1"

[persons.ada]
name = "Ada"
[[persons.ada.signal]]
phone = "+85200000002"
"""


def _policy(*, location: bool) -> str:
    return (
        f'[[conversations]]\nplatform = "signal"\nid = "{ROOM}"\nlabel = "Room one"\n'
        f'persons = ["miles", "ada"]\nlocation = {"true" if location else "false"}\n'
    )


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _rows(engine: Any) -> list[tuple[str, Any]]:
    async with engine.connect() as conn:
        return [tuple(r) for r in (await conn.execute(sa.text(
            "SELECT status, members FROM room_roster ORDER BY id"
        ))).all()]


def _recording(engine: Any, source: FakeRosterSource) -> RecordingRoster:
    return RecordingRoster(source, store=SqlRoomRosterStore(engine), metrics=Metrics())


async def test_a_roster_change_records_one_snapshot(engine: Any) -> None:
    source = FakeRosterSource(groups={ROOM: (MILES,)})
    roster = _recording(engine, source)
    await roster.roster(conversation_id=ROOM)
    source.groups[ROOM] = (MILES, ADA)
    got = await roster.roster(conversation_id=ROOM)
    assert set(got.members) == {MILES, ADA}  # the read itself is unchanged
    assert await _rows(engine) == [
        ("ok", [sorted(MILES)]),
        ("ok", [sorted(MILES), sorted(ADA)]),
    ]


async def test_an_unchanged_roster_records_nothing(engine: Any) -> None:
    source = FakeRosterSource(groups={ROOM: (MILES,)})
    await _recording(engine, source).roster(conversation_id=ROOM)
    await _recording(engine, source).roster(conversation_id=ROOM)  # a restart: no memory
    same = _recording(engine, source)
    await same.roster(conversation_id=ROOM)
    await same.roster(conversation_id=ROOM)
    assert await _rows(engine) == [("ok", [sorted(MILES)])]


async def _names_at(engine: Any, at: datetime) -> Roster | None:
    async with engine.connect() as conn:
        return await SqlRoomRosterStore.roster_at(
            conn, platform="signal", conversation_id=ROOM, at=at)


async def test_a_name_change_alone_records_a_new_snapshot(engine: Any) -> None:
    source = FakeRosterSource(groups={ROOM: (MILES,)},
                              names={"aci-miles": ("Nick One", "miles")})
    roster = _recording(engine, source)
    await roster.roster(conversation_id=ROOM)
    await roster.roster(conversation_id=ROOM)  # unchanged: nothing
    source.names = {"aci-miles": ("Nick Two", "miles")}
    await roster.roster(conversation_id=ROOM)
    assert await _rows(engine) == [("ok", [sorted(MILES)]), ("ok", [sorted(MILES)])]
    held = await _names_at(engine, datetime.now(UTC))
    assert held is not None and held.member_names == {"aci-miles": ("Nick Two", "miles")}


async def test_a_failed_read_between_name_changes_records_unreadable_then_recovers(
    engine: Any,
) -> None:
    source = FakeRosterSource(groups={ROOM: (MILES,)}, names={"aci-miles": ("Nick One",)})
    roster = _recording(engine, source)
    await roster.roster(conversation_id=ROOM)
    source.fail = True
    await roster.roster(conversation_id=ROOM)
    assert await _rows(engine) == [("ok", [sorted(MILES)]), ("unreadable", None)]
    source.fail, source.names = False, {"aci-miles": ("Nick Two",)}
    await roster.roster(conversation_id=ROOM)
    assert [status for status, _ in await _rows(engine)] == ["ok", "unreadable", "ok"]
    held = await _names_at(engine, datetime.now(UTC))
    assert held == Roster(available=True, members=(MILES,),
                          member_names={"aci-miles": ("Nick Two",)})


async def test_a_row_recorded_without_names_reads_back_with_no_names(engine: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO room_roster (platform, conversation_id, status, members, observed_at) "
            "VALUES ('signal', :room, 'ok', CAST(:members AS jsonb), :at)"
        ), {"room": ROOM, "members": '[["+85200000002"]]', "at": T1})
    held = await _names_at(engine, T2)
    assert held is not None and held.members == (ADA,) and held.member_names == {}


async def test_future_roster_does_not_suppress_a_replayed_observation(engine: Any) -> None:
    store = SqlRoomRosterStore(engine)
    roster = Roster(available=True, members=(MILES,))
    assert await store.record(
        platform="signal", conversation_id=ROOM, observed_at=T2, roster=roster)
    engine.update_execution_options(semantic_clock=lambda: T1)
    assert await store.record(
        platform="signal", conversation_id=ROOM, observed_at=T2, roster=roster)
    assert await _names_at(engine, T1) == roster


async def test_a_past_clock_reads_the_roster_recorded_by_then(engine: Any) -> None:
    store = SqlRoomRosterStore(engine)
    t3 = T2 + timedelta(hours=1)
    for at, members, names in ((T1, (MILES,), {"aci-miles": ("Nick One",)}),
                               (t3, (MILES, ADA), {"aci-miles": ("Nick Two",)})):
        await store.record(platform="signal", conversation_id=ROOM, observed_at=at,
                           roster=Roster(available=True, members=members, member_names=names))
    clock = [T2]
    source = RecordedRosterAt(engine, "signal", lambda: clock[0])
    assert await source.roster(conversation_id=ROOM) == Roster(
        available=True, members=(MILES,), member_names={"aci-miles": ("Nick One",)})
    clock[0] = t3
    assert set((await source.roster(conversation_id=ROOM)).members) == {MILES, ADA}
    clock[0] = T1 - timedelta(seconds=1)
    assert await source.roster(conversation_id=ROOM) == Roster(available=False)


async def test_a_failed_past_clock_read_is_unavailable_and_never_raises() -> None:
    unreachable = create_sql_engine("postgresql+asyncpg://nobody@127.0.0.1:1/none")
    try:
        got = await RecordedRosterAt(unreachable, "signal", lambda: T1).roster(conversation_id=ROOM)
    finally:
        await unreachable.dispose()
    assert got == Roster(available=False)


async def test_an_unreadable_roster_is_recorded_unreadable_not_empty(engine: Any) -> None:
    source = FakeRosterSource(groups={ROOM: ()})
    roster = _recording(engine, source)
    await roster.roster(conversation_id=ROOM)  # readable and empty
    source.fail = True
    await roster.roster(conversation_id=ROOM)
    assert await _rows(engine) == [("ok", []), ("unreadable", None)]
    async with engine.connect() as conn:
        held = await SqlRoomRosterStore.roster_at(
            conn, platform="signal", conversation_id=ROOM, at=datetime.now(UTC))
    assert held == Roster(available=False)


@pytest.mark.fresh_database  # renames room_roster mid-test
async def test_a_failed_roster_write_serves_an_unavailable_roster_and_retries(
    engine: Any,
) -> None:
    source = FakeRosterSource(groups={ROOM: (MILES,)})
    metrics = Metrics()
    roster = RecordingRoster(source, store=SqlRoomRosterStore(engine), metrics=metrics)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE room_roster RENAME TO room_roster_away"))
    got = await roster.roster(conversation_id=ROOM)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE room_roster_away RENAME TO room_roster"))
    assert got == Roster(available=False)  # never the live roster, unrecorded
    assert metrics.get("nora_revision_record_failures_total", kind="roster") == 1
    again = await roster.roster(conversation_id=ROOM)
    assert again.members == (MILES,)
    assert await _rows(engine) == [("ok", [sorted(MILES)])]


async def _record(engine: Any, *, at: datetime, location: bool,
                  members: tuple[frozenset[str], ...], backend: str = "file") -> None:
    store = SqlRevisionStore(engine)
    await store.record_config(file="config.toml", path="/c",
                              content=f'[identity]\nbackend = "{backend}"\n',
                              loaded_at=at, hostname="h")
    await store.record_config(file="policy.toml", path="/p", content=_policy(location=location),
                              loaded_at=at, hostname="h")
    await store.record_config(file="identity.toml", path="/i", content=IDENTITY,
                              loaded_at=at, hostname="h")
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id=ROOM,
        roster=Roster(available=True, members=members), observed_at=at)


async def test_the_audience_at_tau_is_the_one_in_effect_across_a_change(engine: Any) -> None:
    await _record(engine, at=T1, location=False, members=(MILES,))
    await _record(engine, at=T2, location=True, members=(MILES, ADA))

    before = await audience_at(engine, platform="signal", conversation_id=ROOM,
                               at=T2 - timedelta(seconds=1))
    after = await audience_at(engine, platform="signal", conversation_id=ROOM, at=T2)

    assert before.status == "ok" and after.status == "ok"
    assert (before.listed, before.location) == (True, False)
    assert before.roster is not None and set(before.roster.members) == {MILES}
    assert after.location is True
    assert after.roster is not None and set(after.roster.members) == {MILES, ADA}
    assert after.circles == (frozenset({"miles"}),)


async def test_before_the_first_record_the_audience_is_unavailable(engine: Any) -> None:
    await _record(engine, at=T1, location=True, members=(MILES,))
    got = await audience_at(engine, platform="signal", conversation_id=ROOM,
                            at=T1 - timedelta(seconds=1))
    assert got.status == "unavailable"
    assert set(got.missing) == {"policy.toml", "identity.toml", "config.toml", "roster"}
    assert got.roster is None and got.location is False


async def test_a_room_with_no_recorded_roster_is_unavailable(engine: Any) -> None:
    await _record(engine, at=T1, location=True, members=(MILES,))
    got = await audience_at(engine, platform="signal", conversation_id="room-2", at=T2)
    assert got.status == "unavailable"
    assert got.missing == ("roster",)


async def test_a_managed_backend_at_tau_has_no_recorded_circles(engine: Any) -> None:
    await _record(engine, at=T1, location=True, members=(MILES,), backend="managed")
    got = await audience_at(engine, platform="signal", conversation_id=ROOM, at=T2)
    assert got.status == "unavailable"
    assert got.missing == ("circles",)
    await _record(engine, at=T2, location=True, members=(MILES,))  # back to the file
    assert (await audience_at(engine, platform="signal", conversation_id=ROOM,
                              at=T2)).status == "ok"


async def test_no_message_body_or_position_reaches_a_roster_row(engine: Any) -> None:
    """A row holds who was in the room and nothing else: no column for text
    or a coordinate, and the values are the accounts' id forms."""
    await _recording(engine, FakeRosterSource(groups={ROOM: (MILES,)})).roster(
        conversation_id=ROOM)
    async with engine.connect() as conn:
        columns = set((await conn.execute(sa.text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'room_roster'"
        ))).scalars())
        row = (await conn.execute(sa.text("SELECT * FROM room_roster"))).mappings().one()
    assert columns == {"id", "platform", "conversation_id", "status", "members",
                       "member_names", "observed_at", "recorded_at", "rebuilt"}
    assert row["members"] == [sorted(MILES)]
