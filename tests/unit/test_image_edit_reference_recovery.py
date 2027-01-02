"""Exercise attached photos through the registered tools with scripted routing."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from nora.agent.room import Room
from nora.agent.tool_deps import MediaDeps, RuntimeDeps, ToolCollaborators, ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.domain.media import ROOM_MEDIA_ROWS, MediaBlob, MediaObject
from nora.domain.models import NormalizedMessage
from nora.domain.ports import ImageResult
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.testing import FakeBlobStore, FakeMediaObjectStore, FakeRecordStore, FakeRosterSource
from tests.builders import HONG_KONG
from tests.fakes import SinkSender

NOW = datetime(2026, 10, 1, 12, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
ORIGINAL = b"synthetic original photo"
READING = "Red paper held in both hands."


class _Provider:
    max_reference_images = 3
    max_gif_frames = 0

    def __init__(self):
        self.calls = []

    async def generate(self, *, prompt, reference_images, reference_resolver, **_):
        originals = [await reference_resolver(ref.marker_code) for ref in reference_images]
        self.calls.append((prompt, originals))
        return ImageResult(status="ok", artifact="https://example.test/image.png")


async def test_image_edit_reference_recovery(tmp_path):
    identity = tmp_path / "identity.toml"
    identity.write_text('[persons.p]\nname = "P"\n[[persons.p.signal]]\nphone = "+10000000001"\n')
    persons = load_persons(identity)
    store, blobs, media, provider = (
        FakeRecordStore(), FakeBlobStore(), FakeMediaObjectStore(), _Provider())
    sha = await blobs.put(data=ORIGINAL)
    code = sha[:6]
    media.objs[sha] = MediaObject(
        sha256=sha, media_type="image/jpeg", size=len(ORIGINAL), source="inbound",
        description=READING, describe_model="fixture",
    )

    async def append(body, age, *, room="g", digest=None):
        held = ((MediaBlob(sha256=digest, media_type="image/jpeg", size=len(ORIGINAL)),)
                if digest else ())
        return await store.append(message=NormalizedMessage(
            "signal", room, "group", "+10000000001", "P", NOW_MS - age, body, {},
            media_blobs=held,
        ))

    original = await append(f"Use this original [image {code}]", 300, digest=sha)
    for age in range(1, 102):
        await append("newer chat", age)
    await append("another room", 10, room="other", digest=sha)
    room = Room(platform="signal", conversation_id="g", roster_source=FakeRosterSource(groups={}),
                persons=persons)
    turn = TurnDeps(store=store, conversation_id="g", conversation_type="group", persons=persons,
                    deliverer=SinkSender(), metrics=Metrics(), room=room)
    media_deps = MediaDeps(image_generator=provider, image_refs_allowed=True, blob_store=blobs,
                           media_store=media, vision_source=object())
    collabs = ToolCollaborators(media=media_deps, runtime=RuntimeDeps(clock=lambda: NOW))
    deps = ToolDeps(zone=HONG_KONG, turn=turn, collaborators=collabs)
    tools = {s.name: s.call for s in build_tool_specs(deps=deps)}

    visual = await tools["media_search"](scope="room", query="red paper")
    assert [picture["handle"] for picture in visual["results"]] == [code]
    assert provider.calls == []
    miss = await tools["media_search"](scope="room", query="original source")
    assert miss["results"] == [] and "transcript_read" in miss["note"]
    (row,) = (await tools["transcript_read"](kind="image"))["messages"]
    assert row["body"].startswith("Use this original")
    recovered = re.search(r"\[image ([a-f0-9]{6})\]", row["body"])[1]
    reading = await tools["media_fetch"](code=recovered)
    assert reading["status"] == "ok" and reading["description"] == READING
    prompt = f"Keep {reading['description']} Add a paper crown."
    made = await tools["image_create"](prompt=prompt, reference_images=[recovered])
    assert made["status"] == "ok"
    assert provider.calls == [(prompt, [ORIGINAL])]
    provider.calls.clear()

    ambiguous = await append("Another possible original", 250, digest=sha)
    candidates = (await tools["transcript_read"](kind="image"))["messages"]
    assert len(candidates) == 2 and provider.calls == []
    await store.hide_message(message_id=ambiguous, now_ms=NOW_MS)

    collision = await append("Different image", 249, digest=code + "0" * 58)
    assert (await tools["media_fetch"](code=recovered))["status"] == "ambiguous"
    assert (await tools["image_create"](prompt=prompt, reference_images=[recovered]))[
        "status"
    ] == "nothing_found"
    await store.hide_message(message_id=collision, now_ms=NOW_MS)
    store.fail_on_recent = True
    assert (await tools["media_fetch"](code=recovered))["status"] == "unavailable"
    store.fail_on_recent = False

    await blobs.delete(key=sha, idle_seconds=0)
    assert (await tools["image_create"](prompt=prompt, reference_images=[recovered]))[
        "status"
    ] == "nothing_found"
    await blobs.put(data=ORIGINAL)
    await store.hide_message(message_id=original, now_ms=NOW_MS)
    assert (await tools["image_create"](prompt=prompt, reference_images=[recovered]))[
        "status"
    ] == "nothing_found"
    assert provider.calls == []

    for age in range(305, 306 + ROOM_MEDIA_ROWS):
        await append("Older photo", age, digest="e1" * 32)
    await append("Recent known photo", 1, digest=sha)
    made = await tools["image_create"](prompt=prompt, reference_images=[recovered])
    assert made["status"] == "ok"
    assert provider.calls == [(prompt, [ORIGINAL])]
    provider.calls.clear()
    missing = await tools["image_create"](prompt=prompt, reference_images=["f1" * 3])
    assert missing["status"] == "unavailable" and "outside" in missing["note"]
    assert provider.calls == []
