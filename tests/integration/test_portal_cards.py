"""A card from the turn that makes it to the person who reads it, on real Postgres with the real
pipeline, document service and door and a scripted model (docs/design/web/cards.md): it is kept
with its line, read by the room's holder alone, and what it names is asked for where it is read.
Generated placeholders."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.api import build_public_door, public_routes
from nora.app.blobs_api import public_blobs
from nora.app.documents_service import DocumentService
from nora.conversation import CardPictureReads
from nora.documents.wire import ClearedReaders
from nora.domain.cards import encode_card_key
from nora.domain.documents import RevisionIn
from nora.domain.lineage import PORTAL
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.testing import FakeBlobStore, FakeMediaObjectStore
from nora.testing.documents import FakeDocumentReaders
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import answering
from tests.integration.portal_world import (
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    owe,
    policy,
    portal_lines,
    process,
)
from tests.unit.test_card_checker import block, card
from tests.web.test_documents_blobs_api_v1 import PNG
from tests.web.test_intake_operations_v1 import _person

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000
TOKENS = {who: f"synthetic-card-token-{n}" for n, who in enumerate((PERSON, OTHER))}
WORDS = "Fixture two ways to spend it"


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    try:
        yield built
    finally:
        await built.engine.dispose()


def _ground(world: World) -> DocumentService:
    return DocumentService(
        readers=FakeDocumentReaders(),
        store=SqlDocumentStore(world.engine), records=world.record_store(),
        media=FakeMediaObjectStore(), media_window=60,
        room_ids=lambda _platform, cid: frozenset({cid}), is_person=answering(lambda _person: True))


async def _turn(world: World, *said: dict[str, Any], cards: bool = True, at_ms: int = MS) -> Echo:
    model = Echo(texts=said)
    nora = process(world, model, cards=_ground(world) if cards else None)
    try:
        await owe(world, "Fixture what now?", at_ms=at_ms)
        await nora.run_next()
    finally:
        await nora.close()
    return model


class Door:
    """The public door over the world's database; `blobs` holds the bytes."""

    def __init__(self, client: Any, blobs: FakeBlobStore) -> None:
        self.client, self.blobs = client, blobs

    async def get(self, path: str, who: str = PERSON) -> Any:
        return await self.client.get(path, headers={"Authorization": f"Bearer {TOKENS[who]}"})

    async def hers(self, who: str = PERSON) -> list[dict[str, Any]]:
        body = await (await self.get("/v1/graph/messages?room=portal", who)).json()
        return [i for i in (body["payload"] or {"items": []})["items"] if i["author"] == "nora"]


async def _door(world: World, aiohttp_client: Any, *, screen: Any = lambda _text: None) -> Door:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    topology = FakeTopologySource(rooms={}, units={UNIT})
    authority = AuthorityService(bindings, FakeStatementRecord(), FakeGrantStore(), topology)
    await authority.publish()
    blobs, rows = FakeBlobStore(), SqlTranscriptHistory(world.engine)
    documents = SqlDocumentStore(world.engine)

    class Live:
        """Access as the world's policy stands when it is asked."""

        def __getattr__(self, name: str) -> Any:
            return getattr(IdentityAccess.for_files(world.persons, world.policy), name)

    class Readers:
        """Who may read a document, by that access."""

        def __getattr__(self, name: str) -> Any:
            return getattr(ClearedReaders(
                Live(), LineagePolicy.from_policy(world.policy, access=Live())), name)

    app = build_public_door(
        routes=public_routes(
            bindings=bindings, sessions=sessions, documents=documents, topology=topology,
            document_readers=Readers(),
            authority=authority, room_label=lambda _p, _c: "", direct_access=Live(),
            primary_unit=lambda: UNIT, transcript=rows, screen=screen),
        blobs=public_blobs(
            bindings=bindings, documents=documents, topology=topology, authority=authority,
            document_readers=Readers(), blobs=blobs, card_pictures=CardPictureReads(
                access=Live(), primary_unit=lambda: UNIT, rows=rows, screen=screen,
                blobs=blobs)),
        metrics=Metrics(), bindings=bindings, sessions=sessions)
    return Door(await aiohttp_client(app), blobs)


async def _document(world: World) -> UUID:
    document_id = uuid4()
    await SqlDocumentStore(world.engine).create(
        document_id=document_id, platform=PORTAL, conversation_id=PERSON, created_by=PERSON,
        revision=RevisionIn(
            title="Fixture plan",
            spec={"version": 1, "root": {"type": "Page", "props": {"title": "Fixture plan"},
                                         "children": []}},
            text="Fixture plan", sha256="1" * 64, media=(), written_by="tag:1"))
    return document_id


async def _photo(world: World, sha: str) -> None:
    """A picture the person sent in their portal room a moment ago."""
    row = await world.record_store().append(
        message=replace(_line(), admitted_unit=UNIT), person_id=PERSON)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row).values(
            media_json=json.dumps([{"sha256": sha, "media_type": "image/png", "size": 24}])))


def _line() -> Any:
    from nora.domain.models import NormalizedMessage

    return NormalizedMessage(PORTAL, PERSON, "dm", PERSON, None,
                             int(datetime.now(UTC).timestamp() * 1000) - 1000,
                             "Fixture look", {}, message_id=str(uuid4()))


async def test_a_card_is_read_with_its_words_by_the_rooms_holder_alone(world, aiohttp_client):
    door = await _door(world, aiohttp_client)
    sha = await door.blobs.put(data=PNG)
    await _photo(world, sha)
    document = await _document(world)
    await _turn(world, {"text": WORDS, "card": card(
        block("Pictures", items=[{"media": sha[:12], "alt": "x"}]),
        block("Open", kind="document", id=str(document)))})

    [line] = await door.hers()
    assert line["text"] == WORDS
    pictures, opened = line["card"]["spec"]["root"]["children"]
    assert opened["props"] == {"kind": "document", "id": str(document)}
    [blob] = line["card"]["blobs"]
    assert blob["hash"] == sha == pictures["props"]["items"][0]["media"]
    path = f"/v1/files/blobs/{blob['key']}"
    shown = await door.get(path)
    assert (shown.status, shown.content_type, await shown.read()) == (200, "image/png", PNG)

    assert await door.hers(OTHER) == []
    theirs, invented = await door.get(path, OTHER), await door.get(
        f"/v1/files/blobs/{encode_card_key(2_000_000, sha)}")
    assert theirs.status == invented.status == 404
    unnamed = await door.blobs.put(data=PNG + b"another")
    assert (await door.get(
        f"/v1/files/blobs/{encode_card_key(int(line['id']), unnamed)}")).status == 404


async def test_a_record_the_reader_lost_is_not_there_and_the_rest_of_the_card_stands(
    world, aiohttp_client,
):
    door = await _door(world, aiohttp_client)
    document = await _document(world)
    await _turn(world, {"text": WORDS, "card": card(
        block("Open", kind="document", id=str(document)), block("Note", title="Fixture note"))})

    async def outcome(who: str = PERSON) -> str:
        return (await (await door.get(f"/v1/files/documents/{document}", who)).json())["outcome"]

    before = await door.hers()
    assert (await outcome(), await outcome(OTHER)) == ("ok", "nothing_found")

    await SqlDocumentStore(world.engine).set_state(
        document_id=document, state="deleted", set_by=PERSON)
    assert await outcome() == "nothing_found"
    after = await door.hers()
    assert after == before
    assert "Fixture plan" not in json.dumps(after)


async def test_whoever_loses_the_room_loses_its_card_and_pictures(world, aiohttp_client):
    door = await _door(world, aiohttp_client)
    sha = await door.blobs.put(data=PNG)
    await _photo(world, sha)
    await _turn(world, {"text": WORDS, "card": card(
        block("Pictures", items=[{"media": sha, "alt": "x"}]))})
    [line] = await door.hers()
    path = f"/v1/files/blobs/{line['card']['blobs'][0]['key']}"
    assert (await door.get(path)).status == 200
    world.policy = policy(direct=frozenset({OTHER}))
    assert await door.hers() == []
    assert (await door.get(path)).status == 404


async def test_a_picture_is_not_given_when_the_room_is_lost_while_it_is_opened(
    world, aiohttp_client,
):
    screened: list[str] = []
    on_the_loop: list[bool] = []

    def screen(text: str) -> None:
        screened.append(text)
        if "Fixture alt" in text:
            on_the_loop.append(threading.current_thread() is threading.main_thread())

    door = await _door(world, aiohttp_client, screen=screen)
    sha = await door.blobs.put(data=PNG)
    await _photo(world, sha)
    await _turn(world, {"text": WORDS, "card": card(
        block("Pictures", items=[{"media": sha, "alt": "Fixture alt"}]))})
    [line] = await door.hers()
    path = f"/v1/files/blobs/{line['card']['blobs'][0]['key']}"
    screened.clear()
    assert (await door.get(path)).status == 200
    assert sum("Fixture alt" in text for text in screened) == 1
    assert on_the_loop == [False, False]

    opened = door.blobs.open

    async def lost_meanwhile(**given: Any) -> Any:
        found = await opened(**given)
        world.policy = policy(direct=frozenset({OTHER}))
        return found

    door.blobs.open = lost_meanwhile  # type: ignore[method-assign]
    assert (await door.get(path)).status == 404


async def test_a_card_the_screen_stops_is_left_out_and_the_words_stand(world, aiohttp_client):
    await _turn(world, {"text": WORDS, "card": card(block("Note", title="Fixture secret"))})
    door = await _door(world, aiohttp_client,
                       screen=lambda text: "stopped" if "secret" in text else None)
    [line] = await door.hers()
    assert (line["text"], line["card"]) == (WORDS, None)


async def test_her_next_turn_reads_what_the_card_said(world):
    await _turn(world, {"text": WORDS, "card": card(
        block("Compare", options=[{"title": "Fixture ferry"}, {"title": "Fixture hill"}]))})
    later = await _turn(world, "Fixture fine",  # type: ignore[arg-type]
                        at_ms=int(datetime.now(UTC).timestamp() * 1000) + 1000)
    assert "[card: Fixture ferry / Fixture hill]" in later.shown[0]["prompt"]


async def test_with_the_setting_off_a_card_is_not_taken_and_the_line_is_kept_as_before(world):
    model = await _turn(world, {"text": WORDS, "card": card(block("Note", title="a"))},
                        {"text": "Fixture alone"}, cards=False)
    assert model.invocations == 1
    [line] = [row for row in await portal_lines(world) if row["is_nora"]]
    assert line["body"] == "Fixture alone"
    assert set(json.loads(line["raw_json"])) == {
        "tag_id", "source", "doctrine_sha256", "message_id", "fulfils",
        "tags_everyone"}
