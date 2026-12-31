"""The v1 `documents` read over the file topology while a declared Discord space's channel
listing is down: its rooms are missing, not absent, so the read is `unavailable`."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from nora.app.api import build_public_door, public_routes
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.resource_registry import room_address, space_address
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.people.adapters.file_backend import FileTopologySource
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from nora.testing import FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.web.document_readers import managed_readers
from tests.web.test_documents_api_v1 import HEADERS_A, TOKEN_A, _publish, _register, _rev

GUILD = "100000000000000777"


async def test_documents_list_is_unavailable_while_a_declared_space_cannot_be_listed(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    policy_path = tmp_path / "policy.toml"
    policy_path.write_text(
        'default = "deny"\n\n'
        '[units.family]\nprimary = true\n\n'
        '[[conversations]]\nplatform = "signal"\nid = "sig-declared"\n'
        'label = "Kitchen"\nunit = "family"\npersons = ["alice"]\n\n'
        '[[conversations]]\nplatform = "discord"\n'
        f'guild = "{GUILD}"\nlabel = "Guild Space"\nunit = "family"\npersons = ["alice"]\n',
        encoding="utf-8",
    )
    listing_down = False

    class _Directory(StaticChannelDirectory):
        def guild_channels(self, *, guild_id: str) -> Any:
            return None if listing_down else super().guild_channels(guild_id=guild_id)

    policy = load_policy(policy_path, channels=_Directory({GUILD: {"chan-1": "Hall"}}))
    topology = FileTopologySource(policy)
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    statements = FakeStatementRecord()
    authority = AuthorityService(bindings, statements, FakeGrantStore(), topology)
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _publish(
        statements, authority,
        Statement(Identity("alice"), Action.VIEW, room_address("signal", "sig-declared"),
                  Effect.ALLOW, authored()),
        Statement(Identity("alice"), Action.VIEW, space_address("discord", GUILD),
                  Effect.ALLOW, authored()),
    )
    store = FakeDocumentStore()
    declared, discovered = uuid4(), uuid4()
    for document_id, platform, room in (
        (declared, "signal", "sig-declared"), (discovered, "discord", f"{GUILD}/chan-1"),
    ):
        await store.create(document_id=document_id, platform=platform, conversation_id=room,
                           created_by="bob", revision=_rev(f"doc in {room}"))
    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions, documents=store,
                             topology=topology, authority=authority,
                             document_readers=managed_readers(
                                 bindings=bindings, topology=topology, authority=authority,
                                 policy=policy)),
        metrics=Metrics(), bindings=bindings, sessions=sessions,
    )
    client = await aiohttp_client(app)

    listed = await client.get("/v1/files/documents", headers=HEADERS_A)
    assert listed.status == 200
    items = (await listed.json())["payload"]["items"]
    assert {item["id"] for item in items} == {str(declared), str(discovered)}

    listing_down = True
    down = await client.get("/v1/files/documents", headers=HEADERS_A)
    assert down.status == 503
    assert (await down.json())["outcome"] == "unavailable"
