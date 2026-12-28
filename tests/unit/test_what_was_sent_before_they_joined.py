"""What a message carried is closed with it: no tool finds a picture, a clip or a shared file of a
message that is closed to somebody here, or says that it is not there when nobody could look."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from nora.agent.tool_deps import ToolDeps
from nora.app.documents_media import resolve_media
from nora.domain.external_files import resolve_file_code
from nora.domain.media import MediaBlob, room_sightings
from nora.domain.models import NormalizedMessage
from nora.obs.logging import bind_tag_id
from nora.testing import FakeMediaObjectStore, FakeRecordStore
from tests.unit import test_computer_import_shared_file as imports
from tests.unit import test_media_fetch_shared_file as fetches
from tests.unit import test_media_search_room as searches
from tests.unit.test_canonical_self_reference import persons
from tests.unit.test_unread_references import _image
from tests.unit.test_video_generation import _tool_rig

__all__ = ["persons"]

PICTURE, CLIP, NOW = "ab" * 32, "cd" * 32, 10_000_000
EVERY_LINE = frozenset(range(1_000))


async def _sent() -> tuple[FakeRecordStore, dict[str, int]]:
    """One picture in two messages, and a clip in a third."""
    store = FakeRecordStore()
    return store, {name: await store.append(message=NormalizedMessage(
        "signal", "ROOM", "group", "+10000000001", "Ada", NOW - ago, name, {},
        media_blobs=(MediaBlob(sha, kind, 4),))) for ago, name, sha, kind in (
            (4_000, "told", PICTURE, "image/jpeg"), (3_000, "again", PICTURE, "image/jpeg"),
            (2_000, "clip", CLIP, "video/mp4"))}


@pytest.mark.parametrize("window", [0, 10], ids=["the days before", "and the recent lines"])
@pytest.mark.parametrize(("closed", "found"), [
    ((), {PICTURE, CLIP}), (("told", "clip"), {PICTURE}), (("told", "again"), {CLIP}),
], ids=["nothing", "one of its two messages", "both"])
async def test_a_picture_is_found_by_a_message_that_is_open(window, closed, found) -> None:
    store, ids = await _sent()
    reach = await room_sightings(
        store, platform="signal", conversation_id="ROOM", now_ms=NOW, window=window,
        closed=frozenset(ids[name] for name in closed))
    assert {one.sha256 for one in reach.sightings} == found


async def test_a_document_takes_no_picture_of_a_closed_message() -> None:
    store, _ = await _sent()

    async def into(closed: Callable[[str, str], Awaitable[frozenset[int]]]) -> Any:
        _, held, _, down = await resolve_media(
            records=store, media=FakeMediaObjectStore(), room_ids=lambda *_: frozenset(),
            now_ms=lambda: NOW, window=10, platform="signal", conversation_id="ROOM",
            document={"root": {"type": "Image", "props": {"media": PICTURE[:12]}}}, closed=closed)
        return held, down

    async def everything(platform: str, conversation_id: str) -> frozenset[int]:
        assert (platform, conversation_id) == ("signal", "ROOM")
        return EVERY_LINE

    async def nothing(*_: str) -> frozenset[int]:
        return frozenset()

    assert await into(nothing) == ((PICTURE,), False)
    assert await into(everything) == ((), False)
    assert await into(_down) == ((), True)


async def _down(*_: Any) -> frozenset[int]:
    raise OSError("nobody could look")


async def _search(persons: Any) -> Any:
    world = {"store": FakeRecordStore(), "media": FakeMediaObjectStore()}
    searches._read(world, searches.DINNER, title="a table", description="noodles")
    await searches._send(world, searches.ROOM_B, searches.DINNER)
    out = await searches._room(persons, world, query="noodles")
    return "nothing_found" if out.get("results") == [] else out["status"]


async def _video(_: Any) -> Any:
    (call, sha), _, _ = await _tool_rig(refs=True)
    bind_tag_id("tag-v")
    return (await call(prompt="her waving", reference=sha[:6]))["status"]


async def _import(tool: str) -> Any:
    source = imports._drive(imports._server())
    store = await imports._store((imports.GROUP, imports.DOC_URL))
    return (await imports._tools(source, imports._Computer(), store)[tool](
        code=imports._code(imports.DOC)))["status"]


async def _fetch(_: Any) -> Any:
    store = await fetches._store(fetches._url(fetches.PHOTO))
    world = fetches._World(fetches._drive(fetches._server()), store)
    return (await world.look(code=fetches._code(fetches.PHOTO)))["status"]


async def _create(persons: Any) -> Any:
    return (await _image(persons))["status"]


@pytest.mark.parametrize("asked", [
    _create, _video, _search, _fetch, lambda _: _import("computer_import"),
    lambda _: _import("file_fetch"),
], ids=["image_create", "video_create", "media_search", "media_fetch", "computer_import",
        "file_fetch"])
async def test_no_tool_finds_what_a_closed_message_carried(asked, persons, monkeypatch) -> None:
    async def everything(_: Any) -> frozenset[int]:
        return EVERY_LINE

    open_ = await asked(persons)
    monkeypatch.setattr(ToolDeps, "closed_lines", everything)
    closed = await asked(persons)
    monkeypatch.setattr(ToolDeps, "closed_lines", _down)
    assert (closed, await asked(persons)) == ("nothing_found", "unavailable") and open_ != closed


async def test_a_shared_file_of_a_closed_message_has_no_code_here() -> None:
    store = await imports._store((imports.GROUP, imports.DOC_URL))

    async def nothing() -> frozenset[int]:
        return frozenset()

    async def everything() -> frozenset[int]:
        return EVERY_LINE

    for closed, status in ((nothing, "ok"), (everything, "nothing_found"), (_down, "unavailable")):
        assert (await resolve_file_code(
            store, code=imports._code(imports.DOC), platform="signal",
            conversation_id=imports.GROUP, now_ms=imports._NOW, closed=closed)).status == status
