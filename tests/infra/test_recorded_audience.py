"""The audience presence is read through is recorded, and read back as of τ.

A roster read is appended to `room_roster` only when its membership or its members'
names change, a managed backend's circles likewise, an unreadable read is recorded as
unreadable, and `audience_at` answers the location setting, roster and circles in effect
at τ from those rows and the recorded config loads, or `unavailable` before any record.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.audience import (
    AudienceHistory,
    RecordedRosterAt,
    RecordingCircles,
    RecordingRoster,
    audience_at,
)
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.ports import Roster
from nora.domain.presence_circles import CircleObservation, CircleUnavailableError
from nora.infra.sql import create_sql_engine
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.obs.metrics import Metrics
from nora.people import ManagedPresenceAccounts
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry
from nora.testing.records import FakeRosterSource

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
                  members: tuple[frozenset[str], ...], backend: str = "file",
                  identity: bool = True) -> None:
    store = SqlRevisionStore(engine)
    await store.record_config(file="config.toml", path="/c",
                              content=f'[identity]\nbackend = "{backend}"\n',
                              loaded_at=at, hostname="h")
    await store.record_config(file="policy.toml", path="/p", content=_policy(location=location),
                              loaded_at=at, hostname="h")
    if identity:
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


async def test_an_interval_answers_at_every_moment_what_a_single_moment_would(
    engine: Any,
) -> None:
    """One read of the interval agrees with `audience_at` before, between and after changes."""
    await _record(engine, at=T1, location=False, members=(MILES,))
    await _record(engine, at=T2, location=True, members=(MILES, ADA))
    t3 = T2 + timedelta(hours=1)
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id=ROOM, roster=Roster(available=False), observed_at=t3)
    first, last = (int(at.timestamp() * 1000) for at in (
        T1 - timedelta(hours=1), t3 + timedelta(hours=1)))

    history = AudienceHistory(engine)
    spans = await history([("signal", ROOM)], first, last)

    assert spans[0].from_ms == first and spans[-1].to_ms == last
    assert all(a.to_ms == b.from_ms for a, b in pairwise(spans))
    for at in (T1 - timedelta(minutes=1), T1, T2 - timedelta(seconds=1), T2, t3):
        ms = int(at.timestamp() * 1000)
        (span,) = [s for s in spans if s.from_ms <= ms < s.to_ms]
        one = await audience_at(engine, platform="signal", conversation_id=ROOM, at=at)
        room = span.rooms[("signal", ROOM)]
        if one.status == "unavailable":
            assert room is None and span.circles is None
            continue
        assert room is not None and one.roster is not None and span.circles is not None
        assert (room.unit is not None) is one.location
        assert room.members == (
            frozenset().union(*one.roster.members) if one.roster.available else None)
        assert set(span.circles.values()) == set(one.circles)
    # Asked again it says the same, and reads no content a second time.
    said: list[str] = []
    sa.event.listen(engine.sync_engine, "before_cursor_execute",
                    lambda _conn, _cursor, statement, *_: said.append(statement))
    assert await history([("signal", ROOM)], first, last) == spans
    assert len(said) == 2 and not any("revision_blob" in one for one in said)


async def test_whoever_of_a_server_could_not_read_a_channel_then_was_not_there(engine: Any) -> None:
    """Whoever is let into a channel later was no reader of it before. A Discord list from before
    it said so is the server's, and says of nobody whether they were in the channel."""
    store, channel = SqlRoomRosterStore(engine), "9/1"
    async with engine.begin() as conn:
        for platform in ("discord", "signal"):
            await conn.execute(sa.text(
                "INSERT INTO room_roster (platform, conversation_id, status, members, observed_at)"
                " VALUES (:platform, :room, 'ok', '[[\"1\"], [\"2\"]]', :at)"
            ), {"platform": platform, "room": channel, "at": T1})
    await _record(engine, at=T1, location=True, members=(MILES,))
    both = (frozenset({"1"}), frozenset({"2"}))
    t3 = T2 + timedelta(hours=1)
    for at, outside in ((T2, {"2"}), (T2, {"2"}), (t3, set())):
        await store.record(platform="discord", conversation_id=channel, observed_at=at,
                           roster=Roster(True, both, outside=frozenset(outside)))
    assert len(await _rows(engine)) == 5  # who is let in is a change, and the same list is none

    rooms = [("discord", channel), ("signal", channel)]
    spans = await AudienceHistory(engine)(
        rooms, *(int(at.timestamp() * 1000) for at in (T1, t3 + timedelta(hours=1))))
    then = [[span.rooms[room].members if span.rooms[room] else "no room" for span in spans]
            for room in rooms]
    assert then == [[None, {"1"}, {"1", "2"}], [{"1", "2"}] * 3]
    recorded = RecordedRosterAt(engine, "discord", lambda: T2)
    assert (await recorded.roster(conversation_id=channel)).readers == both[:1]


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
                       "member_names", "outside", "observed_at", "recorded_at", "rebuilt"}
    assert row["members"] == [sorted(MILES)]


CIRCLE = "circle-1"
T0 = T1 - timedelta(hours=1)
MILES_MEMBER = "planted-member-miles-7731"
ADA_MEMBER = "planted-member-ada-9912"


class _Circles:
    """The provider's circle: scripted members, an outage, or a read held open."""

    def __init__(self, *members: str) -> None:
        self.members = members
        self.fail = False
        self.hold: asyncio.Event | None = None
        self.held = asyncio.Event()

    async def read(self) -> tuple[CircleObservation, ...]:
        if self.fail:
            raise CircleUnavailableError("circle source is unavailable")
        members, hold, self.hold = self.members, self.hold, None
        if hold is not None:
            self.held.set()
            await hold.wait()
        return (CircleObservation(CIRCLE, 1, members),)


async def _managed(
    engine: Any, source: _Circles, *, store: SqlRevisionStore | None = None,
    at: list[datetime] | None = None,
) -> tuple[ManagedPresenceAccounts, FakeBindingStore, FakeIdentityRegistry, Metrics]:
    """Miles and Ada bound to their provider accounts, reads recorded as the agent records."""
    bindings, registry, metrics = FakeBindingStore(), FakeIdentityRegistry(), Metrics()
    for person, member in (("p-miles", MILES_MEMBER), ("p-ada", ADA_MEMBER)):
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
            account=ManagedAccount(
                f"acct-{person}", person, "life360",
                frozenset({Identifier("life360", "member_id", member)}), AccountState.BOUND),
        )
        await registry.ensure_identity(external_id=person, traits={})
    record = RecordingCircles(
        store or SqlRevisionStore(engine), metrics=metrics,
        **({} if at is None else {"clock": lambda: at[0]}))
    accounts = ManagedPresenceAccounts(bindings, registry, source, record)
    return accounts, bindings, registry, metrics


async def _circle_rows(engine: Any) -> list[Any]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.text(
            "SELECT b.content FROM config_revision r JOIN revision_blob b "
            "ON b.sha256 = r.content_sha256 WHERE r.file = 'circles' ORDER BY r.id"))
        return [json.loads(row[0]) for row in rows]


async def test_the_circles_are_recorded_once_per_change(engine: Any) -> None:
    source = _Circles(MILES_MEMBER)
    accounts, bindings, _, _ = await _managed(engine, source)
    await accounts.current_memberships()
    await accounts.current_circles()  # the other read of the same membership
    assert await _circle_rows(engine) == [{CIRCLE: ["p-miles"]}]
    source.members = (MILES_MEMBER, ADA_MEMBER)
    await accounts.current_circles()
    assert await _circle_rows(engine) == [{CIRCLE: ["p-miles"]}, {CIRCLE: ["p-ada", "p-miles"]}]
    # The provider reports the same members: only the binding changes.
    await bindings.revoke_binding(account=Identifier("life360", "member_id", ADA_MEMBER))
    await accounts.current_memberships()
    assert (await _circle_rows(engine))[2:] == [{CIRCLE: ["p-miles"]}]


async def test_a_change_the_other_process_saw_is_told_from_the_newest_record(engine: Any) -> None:
    """Nora and her public door both record: one of them never saw Ada come."""
    nora, door = _Circles(MILES_MEMBER), _Circles(MILES_MEMBER)
    of_nora, *_ = await _managed(engine, nora)
    of_door, *_ = await _managed(engine, door)
    await of_door.current_circles()
    nora.members = (MILES_MEMBER, ADA_MEMBER)
    await of_nora.current_circles()
    await of_door.current_circles()  # Ada has left again, and the door asks first
    assert await _circle_rows(engine) == [
        {CIRCLE: ["p-miles"]}, {CIRCLE: ["p-ada", "p-miles"]}, {CIRCLE: ["p-miles"]}]


async def test_a_managed_audience_at_tau_is_the_circles_recorded_by_then(engine: Any) -> None:
    await _record(engine, at=T0, location=True, members=(MILES,), backend="managed",
                  identity=False)
    source, at = _Circles(MILES_MEMBER), [T1]
    accounts, *_ = await _managed(engine, source, at=at)
    await accounts.current_circles()
    source.members, at[0] = (MILES_MEMBER, ADA_MEMBER), T2
    await accounts.current_circles()
    got = [await audience_at(engine, platform="signal", conversation_id=ROOM, at=tau)
           for tau in (T0, T1, T2)]
    assert (got[0].status, got[0].missing) == ("unavailable", ("circles",))
    assert [(a.status, a.circles) for a in got[1:]] == [
        ("ok", (frozenset({"p-miles"}),)), ("ok", (frozenset({"p-ada", "p-miles"}),))]


async def test_the_file_backend_ignores_a_recorded_circle(engine: Any) -> None:
    accounts, *_ = await _managed(engine, _Circles(MILES_MEMBER), at=[T0])
    await accounts.current_circles()
    await _record(engine, at=T1, location=True, members=(MILES,))
    got = await audience_at(engine, platform="signal", conversation_id=ROOM, at=T1)
    assert (got.status, got.circles) == ("ok", (frozenset({"miles"}),))


@pytest.mark.parametrize("outage", ["circle source", "identity"])
async def test_unreadable_circles_are_recorded_once_and_read_as_unavailable(
    engine: Any, outage: str,
) -> None:
    await _record(engine, at=T0, location=True, members=(MILES,), backend="managed")
    source = _Circles(MILES_MEMBER)
    accounts, _, registry, _ = await _managed(engine, source)
    await accounts.current_circles()
    source.fail, registry.down = outage == "circle source", outage == "identity"
    for read in (accounts.current_circles, accounts.current_memberships):
        with pytest.raises(RuntimeError, match="unavailable"):
            await read()
    assert await _circle_rows(engine) == [{CIRCLE: ["p-miles"]}, None]
    got = await audience_at(engine, platform="signal", conversation_id=ROOM,
                            at=datetime.now(UTC))
    assert (got.status, got.missing) == ("unavailable", ("circles",))
    source.fail = registry.down = False
    await accounts.current_circles()
    assert (await _circle_rows(engine))[2:] == [{CIRCLE: ["p-miles"]}]


async def test_an_unrecorded_circle_is_not_served_and_the_next_read_records_it(
    engine: Any,
) -> None:
    accounts, _, _, metrics = await _managed(engine, _Circles(MILES_MEMBER))
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE config_revision RENAME TO config_revision_away"))
    for read in (accounts.current_circles, accounts.current_memberships):
        with pytest.raises(CircleUnavailableError, match="not recorded"):
            await read()
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE config_revision_away RENAME TO config_revision"))
    assert metrics.get("nora_revision_record_failures_total", kind="circles") == 2
    assert await accounts.current_circles() == {CIRCLE: frozenset({"p-miles"})}
    assert await _circle_rows(engine) == [{CIRCLE: ["p-miles"]}]


async def test_a_write_whose_reply_is_lost_is_not_assumed_to_have_failed(engine: Any) -> None:
    class _LostReply(SqlRevisionStore):
        lose = False

        async def record_config(self, **row: Any) -> str:
            digest = await super().record_config(**row)
            if self.lose:
                raise ConnectionError("reply lost after commit")
            return digest

    source, store = _Circles(MILES_MEMBER), _LostReply(engine)
    accounts, *_ = await _managed(engine, source, store=store)
    await accounts.current_circles()
    source.members, store.lose = (MILES_MEMBER, ADA_MEMBER), True
    with pytest.raises(CircleUnavailableError):
        await accounts.current_circles()
    source.members, store.lose = (MILES_MEMBER,), False
    await accounts.current_circles()  # the earlier state again: it must become the newest
    assert (await _circle_rows(engine))[-1] == {CIRCLE: ["p-miles"]}


async def test_an_older_read_finishing_last_is_never_recorded_as_newer(engine: Any) -> None:
    source = _Circles(MILES_MEMBER)
    accounts, *_ = await _managed(engine, source)

    async def overtaken(newer: tuple[str, ...]) -> asyncio.Task[dict[str, frozenset[str]]]:
        release = source.hold = asyncio.Event()
        source.held.clear()
        older = asyncio.create_task(accounts.current_circles())
        await source.held.wait()
        source.members = newer
        await accounts.current_circles()
        release.set()
        return older

    with pytest.raises(CircleUnavailableError, match="not recorded"):
        await (await overtaken((MILES_MEMBER, ADA_MEMBER)))
    assert await _circle_rows(engine) == [{CIRCLE: ["p-ada", "p-miles"]}]
    # One that saw what the newer read recorded is served.
    served = await (await overtaken((MILES_MEMBER, ADA_MEMBER)))
    assert served == {CIRCLE: frozenset({"p-ada", "p-miles"})}


async def test_no_provider_member_id_reaches_a_row_or_a_log(
    engine: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    source = _Circles(MILES_MEMBER, ADA_MEMBER, "planted-member-unbound-4410")
    accounts, *_ = await _managed(engine, source)
    await accounts.current_circles()
    source.members = (MILES_MEMBER,)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE config_revision RENAME TO config_revision_away"))
    with pytest.raises(CircleUnavailableError):
        await accounts.current_circles()
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE config_revision_away RENAME TO config_revision"))
        stored = str((await conn.execute(sa.text(
            "SELECT b.content, r.file, r.path, r.hostname FROM revision_blob b "
            "JOIN config_revision r ON r.content_sha256 = b.sha256"))).all())
    assert "p-miles" in stored and "circle_record_failed" in caplog.text  # both paths ran
    assert "planted-member" not in stored and "planted-member" not in caplog.text
