"""The files an MCP client is told of and sent, over the real stores and the one real `files` blob
path of every owner (docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

import dataclasses
import json
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from PIL import Image

from nora.app.blobs_api import public_blobs
from nora.conversation.domain.line_files import encode_file_key
from nora.domain.api import (
    Caller,
    CallerKind,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
)
from nora.domain.blobs import HeldBlob
from nora.domain.cards import encode_card_key
from nora.infra.sql.schema import MESSAGES
from nora.media import wire as media_wire
from nora.media.adapters.sent_media_store import SqlSentMedia
from nora.media.app.whole_gallery import WholeGallery
from nora.media.domain.attachments import FileKey
from nora.media.domain.gallery import MediumKey
from nora.media.domain.sent_media import blob_key
from nora.testing import FakeBlobStore, FakeDocumentStore
from nora.testing.documents import FakeDocumentReaders
from nora.web.v1 import build_door
from tests.web.outside_door import HEADERS, outside
from tests.web.past_days_world import NOW, ROOM, UNIT
from tests.web.test_shown_pages_ask_clearance import ALICE, CHAT, F, Shown, _item, _on
from tests.web.test_shown_pages_ask_clearance import shown as shown

pytestmark = pytest.mark.integration


async def test_no_page_of_files_or_cursor_tells_an_mcp_client_of_a_withheld_one(
    shown: Shown,
) -> None:
    """Sent in a group, some hold what is from the private chat: no page ends with one."""
    for n in range(4):
        for ending in ("pdf", "jpg"):
            await shown.sent(f"from-my-chat-{n}.{ending}", {
                "room": ROOM[1], "origin_room": F, "lineage": _on(F, CHAT)})
    for reads in (shown.gallery().list_media, shown.attachments().list_files):
        own = await reads(ALICE, unit=UNIT, limit=50)
        assert sum("from-my-chat" in _name(one) for one in own.payload.items) == 4
    for reads in (shown.gallery().for_outside().list_media,
                  shown.attachments().for_outside().list_files):
        whole = [_key(one) for one in (await reads(ALICE, unit=UNIT, limit=50)).payload.items]
        seen, cursor = [], None
        while True:
            read = await reads(ALICE, unit=UNIT, limit=1, cursor=cursor)
            assert (read.outcome, read.complete, len(read.payload.items)) == (
                ReadOutcome.OK, True, 1)
            seen.append(_key(read.payload.items[0]))
            if (cursor := read.payload.next_cursor) is None:
                break
            assert seen[-1] in str(decode_cursor(cursor)), "it names the row that was told"
        assert seen == whole and len(whole) == 3


def _file(one: Any) -> Any:
    return one.medium.file if hasattr(one, "medium") else one.file


def _name(one: Any) -> str:
    return str(_file(one).name)


def _key(one: Any) -> str:
    return str(_file(one).key.message)


@dataclasses.dataclass
class Files:
    """One file for every owner of the `files` blob path, each of which its person may open."""

    keys: dict[str, str]
    routes: tuple[Any, ...]
    opened: list[str]


PLAIN = b"plain words"


def _held(data: bytes) -> Any:
    return HeldBlob.checked(sha256(data).hexdigest(), data)


def _ok(payload: Any) -> Read[Any]:
    return Read(outcome=ReadOutcome.OK, payload=payload, observed_at=NOW, source="fixture",
                scope=Scope(kind=ScopeKind.SELF))


@pytest.fixture
async def files(shown: Shown) -> Files:
    opened = list[str]()

    class Opened(FakeBlobStore):
        async def open(self, *, key: str) -> Any:
            opened.append(key)
            return await super().open(key=key)

    blobs = Opened()
    drawn = BytesIO()
    Image.new("RGB", (8, 8), "white").save(drawn, "JPEG")
    picture = await blobs.put(data=drawn.getvalue())
    text = await blobs.put(data=PLAIN)
    message, note = "sent-in-friends.jpg", "sent-in-friends.pdf"
    async with shown.world.engine.begin() as conn:
        for name, digest, kind in ((message, picture, "image/jpeg"), (note, text, "text/plain")):
            await conn.execute(sa.text(
                f"UPDATE {MESSAGES.name} SET media_json = :held WHERE graph_id = :id"), {  # noqa: S608
                    "id": _item(name), "held": _listed(digest, name, kind)})

    async def of_a_line(_person: str, key: str) -> Read[Any]:
        opened.append(key)
        return _ok(SimpleNamespace(media_type="text/plain", blob=_held(PLAIN), filename="a.txt",
                                   inline=False, name="a.txt"))

    async def of_a_card(_person: str, key: str) -> Read[Any]:
        opened.append(key)
        return _ok(SimpleNamespace(media_type="image/jpeg", blob=_held(drawn.getvalue())))

    async def of_a_post(_person: str, key: str) -> Read[Any]:
        opened.append(key)
        return _ok(SimpleNamespace(media_type="video/mp4", blob=_held(b"\0\0\0\x18ftypisom")))

    gallery = WholeGallery(
        posts=SimpleNamespace(get_blob=of_a_post, get_medium=of_a_post),  # type: ignore[arg-type]
        store=SqlSentMedia(shown.world.engine),
        authority=media_wire.room_authority(**shown._files_of()), screen=lambda _: None,
        blobs=blobs)
    attachments = media_wire.attachments(
        shown.world.engine, screen=lambda _: None, blobs=blobs, **shown._files_of())
    listed = await attachments.list_files(ALICE, unit=UNIT, limit=50)
    [attached] = [one.key for one in listed.payload.items if _name(one) == note]
    w = shown.world
    return Files({
        "an attachment": attached,
        "a file of a private chat": encode_file_key("0" * 64, 1, "0" * 64),
        "a card's picture": encode_card_key(1, "0" * 64),
        "the full copy of a picture": blob_key(
            FileKey(_item(message).removeprefix("item:"), 1), "full"),
        "the original of a video": MediumKey(UUID(int=1), 1).blob("full"),
    }, public_blobs(
        bindings=w.bindings, documents=FakeDocumentStore(), document_readers=FakeDocumentReaders(),
        topology=w.topology, authority=w.authority, blobs=blobs,
        line_files=SimpleNamespace(open=of_a_line),  # type: ignore[arg-type]
        card_pictures=SimpleNamespace(open=of_a_card),  # type: ignore[arg-type]
        gallery=SimpleNamespace(reads=gallery), attachments=attachments), opened)


def _listed(digest: str, name: str, kind: str) -> str:
    return json.dumps([{"sha256": digest, "size": 9, "filename": name, "media_type": kind}])


async def _asked(files: Files, aiohttp_client: Any, what: str) -> tuple[int, int, Any]:
    """How her own session and her MCP client are answered for one file."""
    path = f"/v1/files/blobs/{files.keys[what]}"

    async def identify(_token: str) -> Caller:
        return Caller(CallerKind.PERSON, person_id=ALICE)

    own = await aiohttp_client(build_door(
        routes=(), blobs=files.routes, identify=identify, record=lambda *_: None,
        trace_id=lambda: None))
    async with own.get(path, headers=HEADERS) as resp:
        mine = resp.status
    assert files.opened
    files.opened.clear()
    status, body = await (await outside(aiohttp_client, ALICE, blobs=files.routes)).get(path)
    return mine, status, body


@pytest.mark.parametrize("what", [
    "an attachment", "a file of a private chat", "a card's picture", "the full copy of a picture",
    "the original of a video"])
async def test_an_mcp_client_is_sent_none_of_the_files_that_stay_with_their_person(
    files: Files, aiohttp_client: Any, what: str,
) -> None:
    mine, status, body = await _asked(files, aiohttp_client, what)
    assert mine == 200, "her own session opens it"
    assert (status, body["outcome"], body["payload"]) == (404, "nothing_found", None)
    assert files.opened == [], "and no owner is asked for it"


async def test_a_post_is_no_medium_an_mcp_client_can_ask_for(files: Files, shown: Shown) -> None:
    gallery = shown.gallery()
    asked: list[str] = []

    async def get_medium(_viewer: str, ref: str) -> Read[Any]:
        asked.append(ref)
        return _ok("the post")

    gallery._posts = SimpleNamespace(get_medium=get_medium)  # type: ignore[assignment]
    assert (await gallery.get_medium(ALICE, "a-post")).payload == "the post"
    read = await gallery.for_outside().get_medium(ALICE, "a-post")
    assert (read.outcome, read.payload, asked) == (ReadOutcome.NOTHING_FOUND, None, ["a-post"])
