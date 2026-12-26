"""The running Nora stamps each server's whole channel listing beside its channels, and a process
that shares only the database knows the channels while that stamp is fresh."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp.test_utils import TestServer

from nora.domain.resource_registry import ChannelObservation, DiscoveredRooms
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.resource_registry import (
    LISTING_FRESH_SECONDS,
    LISTING_STAMP_SECONDS,
    SqlResourceRegistryStore,
    StoredChannelDirectory,
)
from nora.infra.sql.schema_managed import RESOURCE_CHANNEL_LISTING
from nora.platform.bridge.calls import BridgeEndpoint
from nora.platform.bridge.contract import PlatformRoomItem, PlatformServer
from nora.platform.discord.bridge_control import BridgeChannelDirectory, BridgeControlClient
from nora.platform.discord.channels import ClientChannelDirectory
from nora.policy import Policy, load_policy
from nora.subject.platform_bridge import SaidByPlatform, StandInBridge
from tests.fakes import FakeClock, FakeDiscordChannel, FakeDiscordClient, FakeDiscordGuild

GUILD = "100000000000000042"
HALL, SIDE = "100000000000000101", "100000000000000102"
_LISTING = "resource_channel_listing"


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


class _Nora:
    """The running Nora's part: a Discord client, her policy over its cache, and her writer."""

    def __init__(self, engine: Any, path: Any) -> None:
        self.clock, self.engine = FakeClock(), engine
        self.guild = FakeDiscordGuild(int(GUILD))
        self.client: FakeDiscordClient | None = FakeDiscordClient([self.guild])
        self.name(HALL, "hall")
        self.name(SIDE, "side")
        path.write_text(
            'default = "deny"\n[[conversations]]\nplatform = "discord"\n'
            f'guild = "{GUILD}"\nlabel = "Zone"\npersons = "*"\n', encoding="utf-8")
        self.path = path
        self.start()

    def start(self) -> None:
        """Her process begins with nothing in memory."""
        rooms = DiscoveredRooms(clock=self.clock)
        self.policy: Policy = load_policy(
            self.path, channels=ClientChannelDirectory(lambda: self.client), discovery=rooms)
        self.store = SqlResourceRegistryStore(self.engine, rooms)

    def name(self, channel: str, name: str) -> None:
        self.guild.channels = [c for c in self.guild.channels if c.id != int(channel)]
        self.guild.channels.append(FakeDiscordChannel(int(channel), name, self.guild, 0))

    def remove(self, channel: str) -> None:
        self.guild.channels = [c for c in self.guild.channels if c.id != int(channel)]

    async def look(self, *, after: float = 0.0) -> None:
        """One round of her writer, `after` seconds later."""
        self.clock.advance(after)
        self.policy.registry.refresh()
        await self.store.flush()


@pytest.fixture
def nora(engine: Any, tmp_path: Any) -> _Nora:
    return _Nora(engine, tmp_path / "policy.toml")


@pytest.fixture
def directory(engine: Any) -> StoredChannelDirectory:
    return StoredChannelDirectory(engine, DiscoveredRooms(live_only=True))


async def _channels(directory: StoredChannelDirectory) -> Any:
    await directory.refresh({GUILD})
    return directory.guild_channels(guild_id=GUILD)


async def _stamp(engine: Any) -> datetime | None:
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(RESOURCE_CHANNEL_LISTING.c.listed_at))).scalar()


async def _age(engine: Any, seconds: float) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.update(RESOURCE_CHANNEL_LISTING).values(
            listed_at=sa.func.clock_timestamp(type_=sa.DateTime(timezone=True))
            - timedelta(seconds=seconds)))


async def test_a_whole_listing_is_known_to_who_shares_only_the_database(
    nora: _Nora, directory: StoredChannelDirectory,
) -> None:
    assert await _channels(directory) is None

    await nora.look()

    assert await _channels(directory) == {HALL: "hall", SIDE: "side"}


async def test_a_server_that_has_no_channels_is_empty_and_not_unknown(
    nora: _Nora, directory: StoredChannelDirectory,
) -> None:
    nora.guild.channels = []

    await nora.look()

    assert await _channels(directory) == {}


@pytest.mark.parametrize("outage", ["no client", "not sent yet", "left"])
async def test_a_listing_that_is_not_whole_stamps_nothing_and_retires_nothing(
    nora: _Nora, directory: StoredChannelDirectory, engine: Any, outage: str,
) -> None:
    def fail() -> None:
        if outage == "no client":
            nora.client = None
        elif outage == "not sent yet":
            # A restarted client holds the server without its channels until Discord sends it.
            nora.guild.unavailable, nora.guild.channels = True, []
        else:
            nora.client = FakeDiscordClient([])

    held = nora.client, list(nora.guild.channels)
    fail()
    await nora.look()
    assert await _stamp(engine) is None

    nora.client, nora.guild.channels = held
    nora.guild.unavailable = False
    await nora.look(after=LISTING_STAMP_SECONDS)
    first = await _stamp(engine)
    assert first is not None

    held = nora.client, list(nora.guild.channels)
    fail()
    await nora.look(after=LISTING_STAMP_SECONDS)
    assert await _stamp(engine) == first
    assert await _channels(directory) == {HALL: "hall", SIDE: "side"}

    nora.client, nora.guild.channels = held
    nora.guild.unavailable = False
    await nora.look(after=LISTING_STAMP_SECONDS)
    later = await _stamp(engine)
    assert later is not None and later > first


async def test_a_listing_past_its_bound_or_ahead_of_the_clock_is_unknown(
    nora: _Nora, directory: StoredChannelDirectory, engine: Any,
) -> None:
    await nora.look()
    for age, known in ((LISTING_FRESH_SECONDS / 2, True), (LISTING_FRESH_SECONDS, False),
                       (-LISTING_FRESH_SECONDS, False)):
        await _age(engine, age)
        assert (await _channels(directory) is not None) is known, age


async def test_what_is_held_ends_at_its_bound_though_the_database_stopped_answering(
    nora: _Nora, engine: Any, clean_pg_url: str, caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    own = create_sql_engine(clean_pg_url)
    directory = StoredChannelDirectory(own, DiscoveredRooms(live_only=True), clock=clock)
    await nora.look()
    await _age(engine, LISTING_FRESH_SECONDS / 2)
    assert await _channels(directory) is not None
    await own.dispose()

    async with _unreadable(engine):
        assert await _channels(directory) is not None
        clock.advance(LISTING_FRESH_SECONDS / 2)
        assert await _channels(directory) is None
    await own.dispose()
    assert "stored channel listing unavailable" in caplog.text


@asynccontextmanager
async def _unreadable(engine: Any) -> AsyncIterator[None]:
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"ALTER TABLE {_LISTING} RENAME TO hidden_listing"))
    try:
        yield
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"ALTER TABLE hidden_listing RENAME TO {_LISTING}"))


async def test_a_stamp_says_when_the_channels_were_listed_not_when_it_was_written(
    nora: _Nora, directory: StoredChannelDirectory, engine: Any,
) -> None:
    async with _unreadable(engine):
        await nora.look()
    assert nora.store.write_failures == 1
    assert await _channels(directory) is None

    nora.client = None
    await nora.look(after=LISTING_FRESH_SECONDS)

    assert await _stamp(engine) is not None
    assert await _channels(directory) is None


async def test_a_change_and_its_stamp_are_stored_together_or_not_at_all(
    nora: _Nora, directory: StoredChannelDirectory, engine: Any,
) -> None:
    await nora.look()
    nora.name(HALL, "great hall")
    nora.remove(SIDE)

    async with _unreadable(engine):
        await nora.look(after=1)
    assert await _channels(directory) == {HALL: "hall", SIDE: "side"}

    await nora.look(after=1)
    assert await _channels(directory) == {HALL: "great hall"}


async def test_a_removed_channel_is_known_as_removed_to_a_process_that_never_saw_it(
    nora: _Nora, engine: Any,
) -> None:
    await nora.look()
    nora.remove(SIDE)
    await nora.look(after=1)
    rooms = DiscoveredRooms(live_only=True)
    directory = StoredChannelDirectory(engine, rooms)

    assert await _channels(directory) == {HALL: "hall"}
    assert rooms.observed(GUILD) == (
        ChannelObservation(GUILD, HALL, "hall", registered=True, category=""),
        ChannelObservation(GUILD, SIDE, "side", retired=True, registered=True, category=""),
    )


async def test_a_follower_takes_the_last_name_of_a_room_renamed_and_removed_between_reads(
    nora: _Nora, engine: Any,
) -> None:
    rooms = DiscoveredRooms(live_only=True)
    directory = StoredChannelDirectory(engine, rooms)
    policy = load_policy(nora.path, channels=directory, discovery=rooms)
    await nora.look()
    await _channels(directory)
    assert {room.label for room in policy.rooms()} == {"hall", "side"}

    nora.name(SIDE, "attic")
    await nora.look(after=1)
    nora.remove(SIDE)
    await nora.look(after=1)
    await _channels(directory)

    assert {room.label for room in policy.rooms()} == {"hall"}
    assert ChannelObservation(
        GUILD, SIDE, "attic", retired=True, registered=True, category="",
    ) in rooms.observed(GUILD)


async def test_rooms_of_one_name_keep_their_labels_after_a_restart_and_in_a_follower(
    nora: _Nora, engine: Any,
) -> None:
    nora.name(SIDE, "hall")
    await nora.look()
    for channel, category in zip(nora.guild.channels, ("Games", "Work"), strict=True):
        channel.category = FakeDiscordChannel(900, category, nora.guild, 4)
    await nora.look(after=1)
    rooms = DiscoveredRooms(live_only=True)
    directory = StoredChannelDirectory(engine, rooms)
    follower = load_policy(nora.path, channels=directory, discovery=rooms)
    await directory.refresh({GUILD})

    nora.client = None
    nora.start()
    await nora.store.hydrate()

    for policy in (nora.policy, follower):
        assert {room.label for room in policy.rooms()} == {"hall (Games)", "hall (Work)"}


async def test_a_stamp_is_as_old_as_the_bridges_read_of_that_server(
    nora: _Nora, engine: Any,
) -> None:
    slow = 25.0

    class _Slow(SaidByPlatform):
        async def rooms(self, query: Any) -> Any:
            nora.clock.advance(slow)
            return await super().rooms(query)

    async with TestServer(StandInBridge("discord", _Slow(rooms_there=[PlatformRoomItem(
            id=f"{GUILD}/{HALL}", name="hall",
            server=PlatformServer(id=GUILD, name=None))])).app()) as served:
        control = BridgeControlClient(BridgeEndpoint(str(served.make_url("")).rstrip("/"), "t"))
        bridge = BridgeChannelDirectory(control=control, guild_ids=(GUILD,), clock=nora.clock)
        await bridge.refresh()
        await control.close()
    rooms = DiscoveredRooms(clock=nora.clock)
    load_policy(nora.path, channels=bridge, discovery=rooms).registry.refresh()
    await SqlResourceRegistryStore(engine, rooms).flush()

    async with engine.connect() as conn:
        age = (await conn.execute(sa.select(
            sa.func.clock_timestamp() - RESOURCE_CHANNEL_LISTING.c.listed_at))).scalar_one()
    assert age >= timedelta(seconds=slow)


async def test_a_steady_listing_writes_one_stamp_an_interval_and_nothing_else(
    nora: _Nora, engine: Any,
) -> None:
    written: list[str] = []

    @sa.event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _seen(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if not statement.lstrip().upper().startswith("SELECT"):
            written.append(statement.split("(")[0].strip())

    await nora.look()
    assert any("resource_channel_observation" in one for one in written)
    written.clear()

    rounds, pace, intervals = 0, LISTING_STAMP_SECONDS / 5, 4
    while rounds * pace < intervals * LISTING_STAMP_SECONDS:
        rounds += 1
        await nora.look(after=pace)

    assert rounds == 5 * intervals
    assert written == [f"INSERT INTO {_LISTING}"] * intervals


async def test_a_restarted_nora_stamps_only_what_she_listed_herself(
    nora: _Nora, engine: Any,
) -> None:
    await nora.look()
    first = await _stamp(engine)
    held, nora.client = nora.client, None
    nora.start()
    await nora.store.hydrate()

    await nora.look(after=LISTING_STAMP_SECONDS)
    assert await _stamp(engine) == first

    nora.client = held
    await nora.look(after=1)
    later = await _stamp(engine)
    assert later is not None and first is not None and later > first


async def test_a_server_the_policy_leaves_is_neither_stamped_nor_known(
    nora: _Nora, directory: StoredChannelDirectory, engine: Any,
) -> None:
    await nora.look()
    first = await _stamp(engine)
    assert await _channels(directory) is not None

    nora.policy = load_policy(
        nora.path, channels=ClientChannelDirectory(lambda: nora.client),
        source=b'default = "deny"\n[[conversations]]\nplatform = "signal"\nid = "g1"\n'
               b'label = "First"\npersons = "*"\n')
    await nora.look(after=LISTING_STAMP_SECONDS)
    await directory.refresh(set())

    assert await _stamp(engine) == first
    assert directory.guild_channels(guild_id=GUILD) is None


async def test_a_server_without_a_fresh_listing_is_said_once_naming_no_server(
    nora: _Nora, directory: StoredChannelDirectory, engine: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    for _ in range(3):
        await _channels(directory)
    await nora.look()
    for _ in range(3):
        await _channels(directory)
    await _age(engine, LISTING_FRESH_SECONDS)
    for _ in range(3):
        await _channels(directory)

    said = [r.getMessage() for r in caplog.records if "Discord server" in r.getMessage()]
    missing = "1 Discord server(s) without a fresh channel listing from the running Nora"
    assert [line.split(";")[0] for line in said] == [
        missing, "every Discord server has a fresh channel listing", missing]
    assert GUILD not in caplog.text
