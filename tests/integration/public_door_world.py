"""A public door process over real Postgres and the pinned Ory stack, and the people and rows its
reads find. Shared by the door's integration tests; it builds no route itself."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from nora.app.public_door_process import PublicDoorProcess
from nora.config_api import PublicDoorConfig
from nora.config_identity import ManagedOryConfig
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.documents import RevisionIn
from nora.domain.identity import Identifier
from nora.domain.lineage import PORTAL
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.people import KratosSessionOpener
from tests.builders import override_config
from tests.infra.test_direct_transcript import say
from tests.integration.managed_ory import ory_stack

PORTAL_ORIGIN = "https://portal.example"
ROOM = ("signal", "door-room")
UNIT = "family"
POLICY = f"""default = "deny"
[dm]
persons = []
[admin]
persons = []
[units.{UNIT}]
primary = true
[[conversations]]
platform = "{ROOM[0]}"
id = "{ROOM[1]}"
unit = "{UNIT}"
label = "Family"
location = true
persons = []
"""


@pytest.fixture(scope="module")
def ory() -> Iterator[Any]:
    with ory_stack() as stack:
        yield stack


def door_config(
    example_config: Any, tmp_path: Path, ory: Any, *, ory_seconds: float = 30.0, **door: Any,
) -> Any:
    """The example configuration, with the door on over `ory` and files of its own. A busy
    service answers within the default; a test that silences one gives less and waits it out."""
    (tmp_path / "policy.toml").write_text(POLICY, encoding="utf-8")
    (tmp_path / "identity.toml").write_text("", encoding="utf-8")
    managed = ManagedOryConfig(
        kratos_admin_url=ory.kratos_admin, kratos_public_url=ory.kratos_public,
        keto_read_url=ory.keto_read, keto_write_url=ory.keto_write, timeout_seconds=ory_seconds,
    )
    settings = {"enabled": True, "port": 0, "portal_origin": PORTAL_ORIGIN, "pool_size": 2,
                "statement_timeout_seconds": 30.0, **door}
    return override_config(example_config, {
        "policy_file": tmp_path / "policy.toml", "identity_file": tmp_path / "identity.toml",
        "store.data_dir": tmp_path / "data", "presence.enabled": False,
        "identity.backend": "managed", "identity.managed": managed,
        "api.public": PublicDoorConfig(**settings),
    })


@dataclass
class World:
    """A started door, the base URL it listens on, and the person's real Kratos session."""

    process: PublicDoorProcess
    http: aiohttp.ClientSession
    base: str
    person: str
    token: str
    document: uuid.UUID

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def get(self, path: str, **kwargs: Any) -> tuple[int, Any]:
        async with self.http.get(f"{self.base}{path}", **kwargs) as resp:
            return resp.status, json.loads(await resp.text() or "null")


@asynccontextmanager
async def started(cfg: Any) -> AsyncIterator[PublicDoorProcess]:
    process = PublicDoorProcess(cfg)
    await process.start()
    try:
        yield process
    finally:
        await process.shutdown()


async def until_ready(process: PublicDoorProcess) -> None:
    """Ask as the door itself does: again after a round that a busy machine kept past its time."""
    async with asyncio.timeout(60):
        while not await process.readiness.check():  # noqa: ASYNC110 - it sets no event
            await asyncio.sleep(0.05)


@asynccontextmanager
async def door_world(
    cfg: Any, database_url: str, *, publishes: bool = True,
) -> AsyncIterator[World]:
    """Start the door on `cfg`, then give it one person with a session, rooms and rows to read.
    One that does not know every room yet never `publishes`: Nora does, beside it."""
    async with started(cfg) as process, aiohttp.ClientSession() as http:
        person, direct = f"door-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
        token = await _person(process, cfg, person, direct)
        if publishes:
            published = await process.parts.shared.managed.authority.publish()
            assert published.status.value == "complete", published
        document = await _rows(process, database_url, person, direct)
        await until_ready(process)
        yield World(process, http, f"http://127.0.0.1:{process.port}", person, token, document)


async def _person(
    process: PublicDoorProcess, cfg: Any, person: str, direct: str,
) -> str:
    managed = process.parts.shared.managed
    ory = cfg.identity.managed
    calls = process.parts.shared.ory
    admin = KratosClient(calls, ory.kratos_admin_url)
    created, identity = await admin.create_identity(
        external_id=person, traits={"display_name": "Door Person", "social": True})
    assert identity is not None, created
    registered = await managed.bindings.register(
        person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE,
                             display_name="Door Person",
                             kratos_identity_id=identity.kratos_identity_id),
        account=ManagedAccount(
            account_id=str(uuid.uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", direct)}),
            state=AccountState.BOUND),
    )
    assert registered.status.value == "complete", registered
    room = ResourceAddress(ResourceKind.GROUP_ROOM, f"{ROOM[0]}/{ROOM[1]}")
    changed = await managed.statements.change(add=(
        Statement(Identity(person), Action.VIEW, room, Effect.ALLOW, authored()),
        Statement(Identity(person), Action.MANAGE_GRANTS, room, Effect.ALLOW, authored()),
        Statement(Identity(person), Action.DIRECT, ResourceAddress(ResourceKind.UNIT, UNIT),
                  Effect.ALLOW, authored()),
    ), operation_id=f"seed-{uuid.uuid4().hex[:8]}")
    assert changed.status.value == "complete", changed
    opener = KratosSessionOpener(public=KratosPublicClient(calls, ory.kratos_public_url),
                                 admin=admin)
    opened_outcome, opened = await opener.open_session(external_id=person)
    assert opened is not None, opened_outcome
    return opened.token


async def _rows(
    process: PublicDoorProcess, database_url: str, person: str, direct: str,
) -> uuid.UUID:
    """A document and an open errand in the room, direct lines, and an owed portal line."""
    engine = create_sql_engine(database_url)
    try:
        document = uuid.uuid4()
        await process.parts.documents.create(
            document_id=document, platform=ROOM[0], conversation_id=ROOM[1],
            created_by=person, revision=RevisionIn(title="Plans", spec={"version": 1, "root": {
                "type": "Page", "props": {"title": "Plans"}, "children": [{
                    "type": "Section", "props": {"title": "Plans"},
                    "children": [{"type": "Markdown", "props": {"text": "Plans"}}]}]}},
                text="Plans", sha256="a" * 64, media=(), written_by="tag:1"),
        )
        await SqlCognitiveGraph(engine).create(INTENTION, {
            "id": "intention:door", "unit": UNIT, "kind": "intention", "basis": "committed",
            "state": "open", "exposure": "external", "writer": "fixture",
            "asserted_at": datetime.now(UTC), "form": "achieve", "owner": "nora",
            "owed_to": "nora", "content": "Book the hall", "origin_room": f"{ROOM[0]}:{ROOM[1]}",
            "delivery_mode": "when_it_comes_up", "done_when_form": "predicate",
            "done_when": {"kind": "x"},
        })
        access = process.parts.shared.managed.access
        store = SqlRecordStore(engine, direct_owner=access.direct_owner)
        now = int(datetime.now(UTC).timestamp() * 1000)
        await say(store, ROOM, person=None, ts=now - 3_000, body="hello room", kind="group",
                  sender="generated-sender")
        await say(store, ("signal", direct), person=person, ts=now - 2_000, body="hello nora")
        await say(store, ("signal", direct), person=None, ts=now - 1_000, body="hello back",
                  nora=True)
        line = await say(store, (PORTAL, person), person=person, ts=now - 500, body="in the portal")
        async with engine.begin() as conn:
            await SqlBridgeStore(engine).enqueue_work(
                conn, event_id=None, kind="turn", ordinal=1, platform=PORTAL, account_key=PORTAL,
                conversation_id=person, payload={"message_row_id": line})
        return document
    finally:
        await engine.dispose()
