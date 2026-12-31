"""A room that answers to several ids has one id in every answer: the one the rooms list gives."""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any
from uuid import uuid4

from nora.app.api import build_public_door, public_routes
from nora.app.documents_service import primary_room, room_label
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.resource_registry import room_address
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.people.adapters.file_backend import FileTopologySource
from nora.policy import load_policy
from nora.testing import FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.web.document_readers import managed_pages, managed_readers
from tests.web.test_computer_exports_api_v1 import PDF, _Files
from tests.web.test_documents_api_v1 import _rev
from tests.web.test_graph_claims_api_v1 import _FakeSubjectReader, _make_screen, _raw_claim
from tests.web.test_management_reads_api import (
    HEADERS_A,
    TOKEN_A,
    _mint,
    _publish,
    _register_signal,
)

OWN, FORMER = "-100200", "-300"


async def test_what_was_stored_under_a_former_id_says_the_listed_room(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(
        'default = "deny"\n\n[units.family]\nprimary = true\n\n'
        f'[[conversations]]\nplatform = "telegram"\nid = "{OWN}"\nalso_ids = ["{FORMER}"]\n'
        'label = "Kitchen"\nunit = "family"\npersons = ["alice"]\n', encoding="utf-8")
    policy = load_policy(path)
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    statements, topology = FakeStatementRecord(), FileTopologySource(policy)
    authority = AuthorityService(bindings, statements, FakeGrantStore(), topology)
    await _register_signal(bindings, person_id="alice", phone="+15550103333", display_name="Alice")
    _mint(sessions, token=TOKEN_A, person_id="alice")
    await _publish(statements, authority, Statement(
        Identity("alice"), Action.VIEW, room_address("telegram", OWN), Effect.ALLOW, authored()))
    documents, files = FakeDocumentStore(), _Files()
    for room in (OWN, FORMER):
        await documents.create(document_id=uuid4(), platform="telegram", conversation_id=room,
                               created_by="alice", revision=_rev("Plan"))
        await files.add(PDF, room=("telegram", room))
    claims = tuple(_raw_claim(f"c{room}", "Likes tea", origin_room=f"telegram:{room}")
                   for room in (OWN, FORMER))
    client = await aiohttp_client(build_public_door(
        routes=public_routes(
            bindings=bindings, sessions=sessions, documents=documents, exports=files.store,
            document_readers=managed_readers(
                bindings=bindings, topology=topology, authority=authority, policy=policy),
            own_clearances=managed_pages(
                bindings=bindings, topology=topology, authority=authority, policy=policy),
            topology=topology, authority=authority, screen=_make_screen(),
            subject_claims=_FakeSubjectReader({("family", "alice"): claims}),
            room_label=functools.partial(room_label, policy),
            primary_room=functools.partial(primary_room, policy)),
        metrics=Metrics(), bindings=bindings, sessions=sessions))

    async def items(where: str) -> list[dict[str, Any]]:
        answer = await (await client.get(f"/v1/{where}", headers=HEADERS_A)).json()
        assert answer["outcome"] == "ok", answer
        held: list[dict[str, Any]] = answer["payload"]["items"]
        return held

    (listed,) = await items("management/rooms")
    for where in ("files/documents", "files/exports", "graph/claims?unit=family"):
        assert [item["room"] for item in await items(where)] == [
            {"id": listed["id"], "name": "Kitchen"}] * 2, where
