"""Integration tests: the public door knows a Discord server's rooms from what a running Nora stored
in the database they share, over real Postgres and the pinned Ory stack."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa

from nora.app.public_door_process import PublicDoorProcess
from nora.config.reload import ReloadFiles
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
)
from nora.domain.documents import RevisionIn
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import DiscoveredRooms, room_address
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.resource_registry import (
    LISTING_FRESH_SECONDS,
    LISTING_STAMP_SECONDS,
    SqlResourceRegistryStore,
)
from nora.infra.sql.schema_managed import RESOURCE_CHANNEL_LISTING
from nora.obs.metrics import Metrics
from nora.people import ManagedServices, managed_services
from nora.platform.discord.channels import ClientChannelDirectory
from nora.policy import load_policy
from tests.fakes import FakeClock, FakeDiscordChannel, FakeDiscordClient, FakeDiscordGuild
from tests.infra.test_direct_transcript import say
from tests.integration.public_door_world import (
    POLICY,
    UNIT,
    World,
    door_config,
    door_world,
    ory,
    started,
)

pytestmark = pytest.mark.integration

__all__ = ["ory"]

GUILD = "100000000000000203"
HALL, VAULT = "100000000000000301", "100000000000000302"
SERVER_POLICY = POLICY + f"""
[[conversations]]
platform = "discord"
guild = "{GUILD}"
unit = "{UNIT}"
label = "Zone"
persons = []
"""
NEEDS_ROOMS = (
    "/v1/files/documents", "/v1/files/exports", "/v1/management/rooms",
    "/v1/management/resources", f"/v1/graph/threads?unit={UNIT}",
    f"/v1/graph/claims?unit={UNIT}", f"/v1/graph/holdings?unit={UNIT}",
    f"/v1/music/lists?unit={UNIT}",
)


@dataclass
class RunningNora:
    """The writer beside the door: a live Discord cache, her own policy, and what she stores."""

    clock: FakeClock
    engine: Any
    guild: FakeDiscordGuild
    managed: ManagedServices
    files: ReloadFiles
    store: SqlResourceRegistryStore

    def name(self, channel: str, name: str) -> None:
        self.remove(channel)
        self.guild.channels.append(FakeDiscordChannel(int(channel), name, self.guild, 0))

    def remove(self, channel: str) -> None:
        self.guild.channels = [c for c in self.guild.channels if c.id != int(channel)]

    async def look(self) -> None:
        """One round of her writer, long enough after the last to stamp again."""
        self.clock.advance(LISTING_STAMP_SECONDS)
        self.files.policy.registry.refresh()
        await self.store.flush()

    async def change(
        self, person: str, channel: str, *, allow: bool, action: Action = Action.VIEW,
    ) -> None:
        """Give or take a person's access to a channel, and publish it from her registry."""
        held = (Statement(Identity(person), action, _address(channel), Effect.ALLOW,
                          authored()),)
        changed = await self.managed.statements.change(
            operation_id=f"seed-{uuid.uuid4().hex[:8]}",
            **({"add": held} if allow else {"release": held}))
        assert changed.status.value == "complete", changed
        published = await self.managed.authority.publish()
        assert published.status.value == "complete", published

    async def age(self, seconds: float) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(RESOURCE_CHANNEL_LISTING).values(
                listed_at=sa.func.clock_timestamp(type_=sa.DateTime(timezone=True))
                - timedelta(seconds=seconds)))


def _address(channel: str) -> ResourceAddress:
    return room_address("discord", f"{GUILD}/{channel}")


@asynccontextmanager
async def running_nora(cfg: Any, database_url: str) -> AsyncIterator[RunningNora]:
    engine, clock = create_sql_engine(database_url), FakeClock()
    guild = FakeDiscordGuild(int(GUILD))
    client, rooms = FakeDiscordClient([guild]), DiscoveredRooms(clock=clock)
    cache = ClientChannelDirectory(lambda: client)
    files = ReloadFiles(
        policy_path=cfg.policy_file, identity_path=cfg.identity_file, ai_peer=cfg.agent.name,
        metrics=Metrics(), policy_channels=cache, discovered_rooms=rooms)
    try:
        async with aiohttp.ClientSession() as session:
            nora = RunningNora(
                clock, engine, guild,
                # Access is published over a listing of its own, so that is no round of the writer.
                managed_services(managed=cfg.identity.managed, session=session,
                                 policy=load_policy(cfg.policy_file, channels=cache),
                                 engine=engine, credentials={}),
                files, SqlResourceRegistryStore(engine, rooms))
            nora.name(HALL, "hall")
            nora.name(VAULT, "vault")
            yield nora
    finally:
        await engine.dispose()


@asynccontextmanager
async def server_world(
    example_config: Any, tmp_path: Path, ory: Any, database_url: str,
) -> AsyncIterator[tuple[World, RunningNora]]:
    """A door and a running Nora that share a database, and a person who is a member of the hall
    and may view it, with a document and an errand in the hall and a document in the vault."""
    cfg = door_config(example_config, tmp_path, ory)
    cfg.policy_file.write_text(SERVER_POLICY, encoding="utf-8")
    async with door_world(cfg, database_url, publishes=False) as world, running_nora(
            cfg, database_url) as nora:
        await nora.change(world.person, HALL, allow=True)
        await nora.change(world.person, HALL, allow=True, action=Action.MANAGE_GRANTS)
        await nora.managed.bindings.set_membership(
            person_id=world.person, member=True, source="generated",
            scope=Scope(ScopeKind.ROOM, room_scope_id("discord", f"{GUILD}/{HALL}")))
        for channel, title in ((HALL, "Hall plans"), (VAULT, "Vault plans")):
            await world.process.parts.documents.create(
                document_id=uuid.uuid4(), platform="discord",
                conversation_id=f"{GUILD}/{channel}", created_by="generated-author",
                revision=RevisionIn(title=title, spec={"version": 1, "root": {
                    "type": "Page", "props": {"title": title}, "children": []}},
                    text=title, sha256="b" * 64, media=(), written_by="tag:2"))
            # Threads are read from a room that has a recorded line.
            await say(SqlRecordStore(nora.engine), ("discord", f"{GUILD}/{channel}"), person=None,
                      ts=int(datetime.now(UTC).timestamp() * 1000), body="hello", kind="group",
                      sender="generated-sender")
        await SqlCognitiveGraph(nora.engine).create(INTENTION, {
            "id": "intention:hall", "unit": UNIT, "kind": "intention", "basis": "committed",
            "state": "open", "exposure": "external", "writer": "fixture",
            "asserted_at": datetime.now(UTC), "form": "achieve", "owner": "nora",
            "owed_to": "nora", "content": "Sweep the hall",
            "origin_room": f"discord:{GUILD}/{HALL}", "delivery_mode": "when_it_comes_up",
            "done_when_form": "predicate", "done_when": {"kind": "x"},
        })
        yield world, nora


async def _asked(world: World, *paths: str) -> dict[str, tuple[int, str]]:
    answers = {}
    for path in paths:
        status, body = await world.get(path, headers=world.headers)
        answers[path] = status, body["outcome"]
    return answers


async def _said(world: World, path: str, field: str) -> list[str]:
    status, body = await world.get(path, headers=world.headers)
    assert status == 200, (path, body)
    return sorted(item[field] for item in body["payload"]["items"])


async def _room_ids(world: World) -> dict[str, str]:
    _, body = await world.get("/v1/management/resources", headers=world.headers)
    return {item["name"]: item["id"] for item in body["payload"]["items"]}


async def test_the_door_serves_the_rooms_and_what_is_in_them_from_what_nora_stored(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with server_world(example_config, tmp_path, ory, clean_pg_url) as (world, nora):
        await nora.look()
        await world.process.refresh_rooms()

        assert await _said(world, "/v1/management/rooms", "name") == ["#hall", "Family"]
        assert await _said(world, "/v1/files/documents", "title") == ["Hall plans", "Plans"]
        assert await _said(world, f"/v1/graph/threads?unit={UNIT}", "text") == [
            "Book the hall", "Sweep the hall"]
        for path in NEEDS_ROOMS:
            status, body = await world.get(path, headers=world.headers)
            assert status == 200, path
            # A channel this person may not see is never named, nor is anything in it.
            assert "vault" not in json.dumps(body).lower(), path


@pytest.mark.parametrize("listing", ["none", "not whole", "old"])
async def test_without_a_fresh_whole_listing_every_read_that_needs_rooms_is_unavailable(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, listing: str,
) -> None:
    async with server_world(example_config, tmp_path, ory, clean_pg_url) as (world, nora):
        held = list(nora.guild.channels)
        paths = NEEDS_ROOMS
        if listing == "not whole":
            nora.guild.unavailable, nora.guild.channels = True, []
            await nora.look()
        elif listing == "old":
            await nora.look()
            await world.process.refresh_rooms()
            hall = (await _room_ids(world))["#hall"]
            # The door has seen the room by now; what it remembers may not answer either.
            paths += (f"/v1/management/resources/{hall}",
                      f"/v1/management/statements?resource={hall}",
                      f"/v1/management/subjects?within={hall}")
            await nora.age(LISTING_FRESH_SECONDS)
        await world.process.refresh_rooms()

        assert await _asked(world, *paths) == dict.fromkeys(paths, (503, "unavailable"))
        async with world.http.get(f"{world.base}/v1/changes", headers=world.headers) as stream:
            assert stream.status == 200  # it goes on for what the caller alone reads
        assert await _said(world, "/v1/graph/messages?room=accounts", "text") == [
            "hello back", "hello nora"]

        nora.guild.unavailable, nora.guild.channels = False, held
        await nora.look()
        await world.process.refresh_rooms()
        assert {status for status, _ in (await _asked(world, *NEEDS_ROOMS)).values()} == {200}


async def test_a_renamed_a_removed_and_a_newly_allowed_channel_are_taken_up(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with server_world(example_config, tmp_path, ory, clean_pg_url) as (world, nora):
        async def rooms_and_titles() -> tuple[list[str], list[str]]:
            await nora.look()
            await world.process.refresh_rooms()
            return (await _said(world, "/v1/management/rooms", "name"),
                    await _said(world, "/v1/files/documents", "title"))

        assert await rooms_and_titles() == (["#hall", "Family"], ["Hall plans", "Plans"])

        nora.name(HALL, "great hall")
        assert await rooms_and_titles() == (["#great hall", "Family"], ["Hall plans", "Plans"])

        await nora.change(world.person, VAULT, allow=True)
        assert await rooms_and_titles() == (
            ["#great hall", "#vault", "Family"], ["Hall plans", "Plans", "Vault plans"])

        await nora.change(world.person, VAULT, allow=False)
        assert await rooms_and_titles() == (["#great hall", "Family"], ["Hall plans", "Plans"])

        nora.remove(HALL)
        assert await rooms_and_titles() == (["Family"], ["Plans"])


async def test_a_failed_listing_after_a_good_one_leaves_the_door_what_it_had(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with server_world(example_config, tmp_path, ory, clean_pg_url) as (world, nora):
        await nora.look()
        await nora.age(LISTING_FRESH_SECONDS / 2)
        held = await _stamps(nora)

        # A bridge that restarts: its client holds the server before Discord has sent it.
        nora.guild.unavailable, nora.guild.channels = True, []
        await nora.look()
        await world.process.refresh_rooms()

        assert await _stamps(nora) == held
        assert await _said(world, "/v1/management/rooms", "name") == ["#hall", "Family"]


async def _stamps(nora: RunningNora) -> list[Any]:
    async with nora.engine.connect() as conn:
        return list((await conn.execute(sa.select(RESOURCE_CHANNEL_LISTING))).all())


async def test_a_server_that_leaves_the_policy_leaves_the_door_and_holds_up_no_read(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with server_world(example_config, tmp_path, ory, clean_pg_url) as (world, nora):
        await nora.look()
        await world.process.refresh_rooms()
        assert await _said(world, "/v1/management/rooms", "name") == ["#hall", "Family"]

        world.process.cfg.policy_file.write_text(POLICY, encoding="utf-8")
        await world.process.reload.apoll()
        await nora.age(LISTING_FRESH_SECONDS)
        await world.process.refresh_rooms()

        assert await _said(world, "/v1/management/rooms", "name") == ["Family"]
        assert await _said(world, "/v1/files/documents", "title") == ["Plans"]


async def test_a_running_door_reads_the_rooms_at_boot_and_again_by_itself(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    cfg.policy_file.write_text(SERVER_POLICY, encoding="utf-8")

    def labels(process: PublicDoorProcess) -> list[str]:
        return sorted(room.label for room in process.parts.policy.rooms())

    async with running_nora(cfg, clean_pg_url) as nora:
        await nora.look()
        async with started(cfg) as booted:
            assert labels(booted) == ["Family", "hall", "vault"]

        process = PublicDoorProcess(cfg, reload_seconds=0.05)
        running = asyncio.ensure_future(process.run())
        try:
            async with asyncio.timeout(60):
                while not process.listening:
                    assert not running.done()
                    await asyncio.sleep(0.05)
                nora.name(HALL, "great hall")
                await nora.look()
                while "great hall" not in labels(process):
                    assert not running.done()
                    await asyncio.sleep(0.05)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
            await process.shutdown()
