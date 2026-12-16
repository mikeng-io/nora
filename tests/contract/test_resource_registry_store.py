"""Postgres holds the discovery record across registry instances."""

import asyncio
from contextlib import asynccontextmanager

import pytest
import sqlalchemy as sa

from nora.app.composition_runtime import _persist_discovered_rooms
from nora.domain.resource_registry import DiscoveredRooms
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.resource_registry import SqlResourceRegistryStore
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from tests.unit.test_registry_keeps_policy_answers import (
    DISCOVERED,
    FIRST_GUILD,
    SECOND_GUILD,
    live_channels,
    write_policy_shape,
)

CID = f"{FIRST_GUILD}/{DISCOVERED}"


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def policy_path(tmp_path):
    path = tmp_path / "policy.toml"
    write_policy_shape(path)
    return path


@asynccontextmanager
async def _unreadable_table(engine):
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE resource_channel_observation RENAME TO hidden_resource_channel"
        ))
    try:
        yield
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "ALTER TABLE hidden_resource_channel RENAME TO resource_channel_observation"
            ))


async def test_discovered_rooms_survive_a_restart(engine, policy_path):
    original = DiscoveredRooms()
    policy = load_policy(
        policy_path, channels=StaticChannelDirectory(live_channels()), discovery=original,
    )
    assert policy.conversation("discord", CID).label == "Projects"
    await SqlResourceRegistryStore(engine, original).flush()

    restored = DiscoveredRooms()
    restarted = load_policy(policy_path, channels=StaticChannelDirectory(), discovery=restored)
    assert restarted.conversation("discord", CID) is None

    await SqlResourceRegistryStore(engine, restored).hydrate()

    room = restarted.conversation("discord", CID)
    assert room is not None and room.label == "Projects" and room.discovered


async def test_an_unreadable_table_starts_empty(engine, policy_path, caplog):
    record = DiscoveredRooms()
    store = SqlResourceRegistryStore(engine, record)
    channels = {FIRST_GUILD: {}}
    directory = StaticChannelDirectory(channels)
    async with _unreadable_table(engine):
        await store.hydrate()
    assert "resource registry startup read unavailable" in caplog.text

    policy = load_policy(policy_path, channels=directory, discovery=record)
    assert policy.conversation("discord", CID) is None

    channels.update(live_channels())
    assert policy.conversation("discord", CID) is not None


async def test_a_complete_read_after_an_unread_start_retires_stale_rows(
    engine, policy_path, caplog,
):
    channels = live_channels()
    original = DiscoveredRooms()
    original_policy = load_policy(
        policy_path, channels=StaticChannelDirectory(channels), discovery=original,
    )
    kept_cid = f"{SECOND_GUILD}/{DISCOVERED}"
    assert original_policy.conversation("discord", CID).label == "Projects"
    assert original_policy.conversation("discord", kept_cid).label == "Sketches"
    await SqlResourceRegistryStore(engine, original).flush()

    current = DiscoveredRooms()
    store = SqlResourceRegistryStore(engine, current)
    current_channels = {FIRST_GUILD: {}}
    current_policy = load_policy(
        policy_path, channels=StaticChannelDirectory(current_channels), discovery=current,
    )
    async with _unreadable_table(engine):
        await store.hydrate()
        assert "resource registry startup read unavailable" in caplog.text
        current_policy.registry.refresh()
        await store.flush()
    await store.flush()

    restored = DiscoveredRooms()
    await SqlResourceRegistryStore(engine, restored).hydrate()
    restarted = load_policy(policy_path, channels=StaticChannelDirectory(), discovery=restored)
    assert restarted.conversation("discord", CID) is None
    assert restarted.conversation("discord", kept_cid).label == "Sketches"
    assert store.write_failures == 1


async def test_a_failed_write_keeps_memory_and_is_counted(engine, policy_path):
    record = DiscoveredRooms()
    store = SqlResourceRegistryStore(engine, record)
    channels = live_channels()
    policy = load_policy(
        policy_path, channels=StaticChannelDirectory(channels), discovery=record,
    )
    registered = policy.conversation("discord", CID)
    assert registered is not None

    async with _unreadable_table(engine):
        await store.flush()
        assert store.write_failures == 1
        channels.clear()
        assert policy.conversation("discord", CID) == registered

    await store.flush()
    restored = DiscoveredRooms()
    await SqlResourceRegistryStore(engine, restored).hydrate()
    restarted = load_policy(policy_path, channels=StaticChannelDirectory(), discovery=restored)
    assert restarted.conversation("discord", CID) == registered

async def test_shutdown_saves_discovery_since_the_last_periodic_write(engine, policy_path):
    first_flush = asyncio.Event()

    class ObservedStore(SqlResourceRegistryStore):
        async def flush(self) -> None:
            await super().flush()
            first_flush.set()

    discovery = DiscoveredRooms()
    channels = live_channels()
    policy = load_policy(
        policy_path, channels=StaticChannelDirectory(channels), discovery=discovery,
    )
    store = ObservedStore(engine, discovery)
    writer = asyncio.create_task(_persist_discovered_rooms(policy, store))
    try:
        async with asyncio.timeout(5):
            await first_flush.wait()
        assert policy.conversation("discord", CID).label == "Projects"
        channels[FIRST_GUILD][DISCOVERED] = "Projects renamed"
    finally:
        writer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writer

    restarted = DiscoveredRooms()
    await SqlResourceRegistryStore(engine, restarted).hydrate()
    recovered = load_policy(policy_path, channels=StaticChannelDirectory(), discovery=restarted)
    assert recovered.conversation("discord", CID).label == "Projects renamed"


async def test_the_writer_flushes_again_after_an_unexpected_failure(engine, policy_path, caplog):
    recovered = asyncio.Event()

    class FaultyStore(SqlResourceRegistryStore):
        fail = True

        async def flush(self) -> None:
            if self.fail:
                self.fail = False
                raise RuntimeError("unexpected writer failure")
            await super().flush()
            recovered.set()

    discovery = DiscoveredRooms()
    policy = load_policy(
        policy_path, channels=StaticChannelDirectory(live_channels()), discovery=discovery,
    )
    writer = asyncio.create_task(_persist_discovered_rooms(policy, FaultyStore(engine, discovery)))
    ready = asyncio.create_task(recovered.wait())
    try:
        async with asyncio.timeout(15):
            done, _ = await asyncio.wait({writer, ready}, return_when=asyncio.FIRST_COMPLETED)
        assert ready in done and not writer.done()
        assert "resource registry background write failed (RuntimeError)" in caplog.text

        restored = DiscoveredRooms()
        await SqlResourceRegistryStore(engine, restored).hydrate()
        restarted = load_policy(policy_path, channels=StaticChannelDirectory(), discovery=restored)
        assert restarted.conversation("discord", CID).label == "Projects"
    finally:
        ready.cancel()
        await asyncio.gather(ready, return_exceptions=True)
        if not writer.done():
            writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)


async def test_concurrent_flushes_wait_for_the_previous_transaction(engine, policy_path):
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()
    transactions = []

    class DelayedEngine:
        @asynccontextmanager
        async def begin(self):
            transactions.append("begin")
            if len(transactions) == 1:
                first_started.set()
                await release_first.wait()
            async with engine.begin() as conn:
                yield conn

    async def flush_again():
        second_started.set()
        await store.flush()

    discovery = DiscoveredRooms()
    channels = live_channels()
    policy = load_policy(
        policy_path, channels=StaticChannelDirectory(channels), discovery=discovery,
    )
    store = SqlResourceRegistryStore(DelayedEngine(), discovery)
    policy.registry.refresh()
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(store.flush())
        await first_started.wait()
        channels[FIRST_GUILD][DISCOVERED] = "Projects renamed"
        policy.registry.refresh()
        tasks.create_task(flush_again())
        await second_started.wait()
        assert transactions == ["begin"]
        release_first.set()

    assert transactions == ["begin", "begin"]
    restored = DiscoveredRooms()
    await SqlResourceRegistryStore(engine, restored).hydrate()
    restarted = load_policy(policy_path, channels=StaticChannelDirectory(), discovery=restored)
    assert restarted.conversation("discord", CID).label == "Projects renamed"
