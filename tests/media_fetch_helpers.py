"""`media_fetch` — reading a stored image back through MiMo (DEC-56, R-33).

The tool's own logic: resolve a handle within THIS conversation's `media_json`,
confirm it is an image, decrypt the blob Nora holds, describe it under a cache
keyed by content hash, and screen the untrusted description on every serve.

The MiMo call itself is a duck-typed collaborator here (a counting stub), exactly
as `route_source` is in `tests/test_routes.py` — the raw call is exercised
against a fake server in `tests/test_vision.py`. The blob store and the audit
store are the REAL implementations (a `FilesystemBlobStore` over a tmp dir and a
`SqlRecordStore`), because both are `nora.domain.ports` ports and a test fake of
either would need the shared contract suite (CLAUDE.md); the real ones are cheap.
"""

from __future__ import annotations

import base64
import hashlib

import pytest

from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS
from nora.agent.guards import Deliverer
from nora.agent.room import Room
from nora.agent.tool_deps import MediaDeps, MemoryDeps, ToolCollaborators, ToolDeps, TurnDeps
from nora.agent.tools import build_tools
from nora.doctrine.loader import DoctrineStore
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.infra.blobs import FilesystemBlobStore
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.vision import MediaComprehender, VisionCache, VisionResult
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.test_doctrine_loader import write

TARGET = ConversationTarget("signal", "g1", "group")

RED_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
PNG_SHA = hashlib.sha256(RED_PNG).hexdigest()
# A base64 32-byte key, the shape the env var carries.
KEY_A = base64.b64encode(b"\x01" * 32).decode()
KEY_B = base64.b64encode(b"\x02" * 32).decode()


class CountingVision:
    """A MiMo stand-in that counts calls, so a cache hit is provable. Returns a
    real `VisionResult`, the value the client returns — never a bare dict, so a
    test cannot pass by agreeing with a wrong shape."""

    def __init__(self, description: str = "A red one-pixel square.") -> None:
        self.calls = 0
        self.description = description
        self.available = True
        # The PROMPT is recorded because the authored frame around a
        # caller-supplied question is only checkable here. A double that
        # recorded call counts alone would stay green on `prompt = question`
        # (no frame at all).
        self.prompts: list[str] = []

    async def describe(self, *, data: bytes, media_type: str,
                       prompt: str = "", model: str = "",
                       provider: str = "omniroute",
                       max_bytes: int | None = None,
                       windows: int | None = None) -> VisionResult:
        self.calls += 1
        self.prompts.append(prompt)
        if not self.available:
            return VisionResult(available=False, reason="timeout")
        return VisionResult(available=True, description=self.description)


async def _append_image(store, *, conversation_id: str, sha256: str,
                        media_type: str = "image/png", ts: int = 100) -> None:
    """One message whose only content is an image Nora holds — the row carries
    `media_json`, which is what `media_fetch` resolves against."""
    blob = MediaBlob(sha256=sha256, media_type=media_type, size=len(RED_PNG), filename=None)
    await store.append(message=NormalizedMessage(
        "signal", conversation_id, "group", "+852111", "Miles", ts,
        f"[image {sha256[:6]}]", {}, media_blobs=(blob,),
    ))


@pytest.fixture
async def wiring(tmp_path, record_pg_url):
    store = SqlRecordStore(create_sql_engine(record_pg_url))

    blobs = FilesystemBlobStore(tmp_path / "media", cipher=BlobCipher.from_base64(KEY_A))
    stored_sha = await blobs.put(data=RED_PNG)
    assert stored_sha == PNG_SHA

    persons_file = tmp_path / "identity.toml"
    persons_file.write_text(
        "[persons.miles]\nname = \"Miles\"\n[[persons.miles.signal]]\nphone = \"+852111\"\n"
    )
    pdir = tmp_path / "doctrine"
    pdir.mkdir()
    write(pdir, "identity.md", name="soul", order=10, body="You are Nora.")
    doctrine = DoctrineStore(pdir, canary="C", metrics=Metrics()).get()
    deliverer = Deliverer(store=store, adapter=SinkSender(), target=TARGET, doctrine=doctrine,
                          canary="C", tag_id="t1", nora_sender_id="nora",
                          message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="tag",
                          metrics=Metrics())
    metrics = Metrics()
    persons = load_persons(persons_file)
    room = Room(platform="signal", conversation_id="g1", roster_source=None, persons=persons)
    vision = CountingVision()
    cache = VisionCache()

    def build(*, vision_source=vision, blob_store=blobs, vision_cache=cache,
              describe_models=None, describe_providers=None, media_store=None,
              video_readings=None, video_max_chunks=None, video_chunk_seconds=None):
        # Image-only by default, the shipped configuration: audio and video are
        # wired but inert until a model is named for them. The model is NAMED,
        # not "": an empty model means «not configured» and is answered
        # `unavailable`, so "" here would turn every image test into a
        # describer-off test.
        describe_models = (
            {"image": "test/image-model"} if describe_models is None else describe_models
        )
        media_kwargs: dict = {
            "vision_source": vision_source,
            "blob_store": blob_store,
            "vision_cache": vision_cache,
            "describe_models": describe_models,
            "describe_providers": describe_providers,
            "media_store": media_store,
            "video_readings": video_readings,
        }
        if video_max_chunks is not None:
            media_kwargs["video_max_chunks"] = video_max_chunks
        if video_chunk_seconds is not None:
            media_kwargs["video_chunk_seconds"] = video_chunk_seconds
        tools = build_tools(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=store, conversation_id="g1", conversation_type="group",
                    persons=persons, deliverer=deliverer, metrics=metrics,
                    room=room, question="what is in the photo", context_window=40,
                ),
                collaborators=ToolCollaborators(media=MediaDeps(**media_kwargs)),
            ),
        )
        return {t.tool_name: t for t in tools}["media_fetch"]

    def build_all(**kw):
        """Every tool, not just `media_fetch`: `transcript_read` is the EIGHTH transcript
        builder, so its media join is reachable only through the full registry."""
        cid = kw.pop("conversation_id", "g1")
        memory = kw.pop("memory", MemoryDeps())
        tools = build_tools(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=store, conversation_id=cid, conversation_type="group",
                    persons=persons, deliverer=deliverer, metrics=metrics,
                    room=Room(platform="signal", conversation_id=cid, roster_source=None,
                              persons=persons),
                    question="what is in the photo", context_window=40,
                ),
                collaborators=ToolCollaborators(
                    memory=memory,
                    media=MediaDeps(
                        vision_source=vision, blob_store=blobs, vision_cache=cache,
                        describe_models={"image": "test/image-model"},
                        **kw,
                    ),
                ),
            ),
        )
        return {t.tool_name: t for t in tools}

    ctx = {"store": store, "blobs": blobs, "vision": vision, "cache": cache,
           "metrics": metrics, "build": build, "build_all": build_all,
           "tmp_path": tmp_path}
    try:
        yield ctx
    finally:
        await store.aclose()


async def _call(tool, **kw):
    return await tool._tool_func(**kw)


# ---- the ok path -------------------------------------------------------------


# ---- the generic URL path (DEC-56) -------------------------------------------
# A `media_fetch(url=…)` ingestion is the cross-tool read path: ANY tool that
# surfaces an image/video URL — social_fetch media rows, web_fetch page images,

# a future tool — funnels into the same describe pipeline. The downloader is a
# real byte/time-bounded GET; these tests stub `_download_media` (the module's
# own seam) so the URL-path LOGIC is pinned without a network dependency.


async def _fake_download(monkeypatch, data=RED_PNG, media_type="image/png"):
    async def fake_download(url: str) -> tuple[bytes, str]:
        return data, media_type
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)


# ---- an Instagram PAGE link is routed, never downloaded ---------------------
#
# A reel, post, story or profile link is an HTML page. `media_fetch` answers

# it at once, naming `social_fetch`, whose result hands each item's file
# url back to `media_fetch`. The downloader must never run for one.

_INSTAGRAM_PAGES = (
    "https://www.instagram.com/reel/SynthReel01/",
    "https://www.instagram.com/reels/SynthReel01/?igsh=c3ludGhldGlj",
    "https://www.instagram.com/p/SynthPost_2/",
    "https://instagram.com/stories/some.account/3000000000000000001",
    "https://www.instagram.com/stories/some.account/",
    "https://www.instagram.com/some.account/",
)


# ---- the cache: no second MiMo call for the same content hash ----------------


# ---- VisionCache as a read-through over the durable store --------------------
# The LRU is per-process, so without the durable store every restart drops
# every description and the next sighting of an image pays MiMo again. Stickers
# repeat over weeks.


# ---- the untrusted-egress screen, on EVERY serve -----------------------------


# ---- resolution: scope, window, ambiguity ------------------------------------


# ---- non-image blobs, before any MiMo call -----------------------------------

# A voice note with audio switched off is `unavailable` (a wiring gap — «I
# couldn't check»), while a blob no describer reads is `not_an_image`. Both
# assertions, including «before any model call», live in
# `tests/test_media_describers.py`.


# ---- unavailable: absent, corrupt, and the wiring gate -----------------------


# ---- inert-by-config: the gate -----------------------------------------------


# ---- R-33: the named rule test (DEC-56) --------------------------------------


# ---- MediaComprehender: bytes to a comprehension -----------------------------
# One model pass, three fields. These tests pin the adapter's own contract in
# isolation; the job that schedules it is `tests/unit/test_media_comprehension.py`.


class _RecordingVisionClient:
    """A minimal `VisionClient` stand-in that records every `describe` call it
    received. Recording is the point: `client.calls == []` is what proves a
    lottie's JSON bytes never reached a vision model — a double that didn't
    record would make that assertion vacuous."""

    def __init__(self, *, result: VisionResult | None = None) -> None:
        self.result = result or VisionResult(
            available=True,
            description='{"title": "a cat", "description": "a cartoon cat", '
                        '"content": ""}',
        )
        self.calls: list[tuple[bytes, str, str]] = []
        self.completions: list[str] = []

    async def describe(self, *, data: bytes, media_type: str,
                       prompt: str = "", model: str = "",
                       provider: str = "omniroute",
                       max_bytes: int | None = None,
                       windows: int | None = None) -> VisionResult:
        self.calls.append((data, media_type, prompt))
        return self.result

    async def complete(self, *, prompt: str, text: str, model: str = "") -> str:
        self.completions.append(text)
        return '{"title": "a cat", "description": "a cartoon cat"}'


def _comprehender(client) -> MediaComprehender:
    return MediaComprehender(
        client=client,
        describe_models={"image": "mimo", "video": "k3", "audio": "mimo"},
        text_model="mimo",
    )


# ---- the two layers ----------------------------------------------------------
#
# Layer 1 serves what the spawned comprehension already read at ingest — no
# model call, no wait, and the SAME reading the transcript rendered a line of,
# so the tool cannot contradict the prompt about what a picture shows.
#
# Layer 2 takes a caller-supplied question, reads the media AGAIN with it,
# bypasses the cache on read and WRITES NOTHING BACK. That is not an
# optimisation: the cache rests on "a description is a pure function of the
# BYTES, so a sha256 hit is valid forever", and a query-conditioned answer is a
# function of (bytes, question). Writing one to `media_objects.description`
# would poison that hash for every room and every future sighting of the same
# image.


def _comprehended(sha: str, **kw) -> MediaObject:
    base: dict = {
        "sha256": sha, "media_type": "image/png", "size": len(RED_PNG),
        "source": "inbound", "title": "a red square",
        "description": "a single red pixel",
        "content": "", "created_at_ms": 1,
    }
    base.update(kw)
    return MediaObject(**base)


# ---- a shared item's cover says it is one -----------------------------------
#
# A reel shared into a room arrives as a `[shared reel …]` line and its still
# picture. The transcript labels the picture `[cover image …]`, and the RESULT
# says what it served too, so one frame is never answered as the whole reel.


# ---- the deliberate look chunks too ------------------------------------------


class _WindowVision:
    """A describer that answers per window and records the bytes it saw, so
    "three windows reached a model" is provable rather than asserted."""

    def __init__(self, *, answers: list[str] | None = None) -> None:
        self.answers = answers
        self.calls: list[bytes] = []
        #: The `windows` each call carried — the serial factor the client's
        #: per-call ceiling divides by. Recorded so a `media_fetch` that drops
        #: it fails a test.
        self.windows: list[int | None] = []

    async def describe(self, *, data: bytes, media_type: str,
                       prompt: str = "", model: str = "",
                       provider: str = "omniroute",
                       max_bytes: int | None = None,
                       windows: int | None = None) -> VisionResult:
        self.calls.append(data)
        self.windows.append(windows)
        if self.answers is None:
            return VisionResult(
                available=True, description=f"segment {len(self.calls)}")
        index = len(self.calls) - 1
        answer = self.answers[index] if index < len(self.answers) else ""
        if not answer:
            return VisionResult(available=False, reason="timeout")
        return VisionResult(available=True, description=answer)


def _ffmpeg(duration: str):
    """An ffmpeg/ffprobe stand-in for `cut_video`, patched in at the module
    boundary `media_fetch` calls it through. `cut_video` owns an injectable
    RUNNER, which is the seam this reaches — no ffmpeg binary is invoked and no
    real video bytes are needed."""
    async def run(args, timeout_seconds, data):
        if args[0] == "ffprobe":
            return 0, duration.encode(), b""
        start = args[args.index("-ss") + 1]
        return 0, f"window@{start}".encode(), b""
    return run


# ---- ADR 0015: how to report a status rides in the result -------------------

_DASHES = ("—", "–")


# ---- the video reading cache (migration 0061) --------------------------------
#
# The sha256 cache excludes video and a clip by URL has no stored comprehension,
# so without this cache EVERY ask re-reads the clip. It is keyed on everything a
# reading depends on, so what it must prove is both halves — a repeat is free,
# and any change of input is a miss, never a stale hit.

def _video_download(monkeypatch, data: bytes = b"reel-bytes"):
    async def fake_download(url: str) -> tuple[bytes, str]:
        return data, "video/mp4"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)


# ---- the video reading cache: every input is in the key (DEC-198) ------------

def _cached_build(wiring, vision, readings, **kw):
    kw.setdefault("describe_models", {"video": "mimo-v2.6-flash"})
    kw.setdefault("describe_providers", {"video": "opencode-go"})
    return lambda **more: wiring["build"](
        vision_source=vision, video_readings=readings, **{**kw, **more})


def _flaky_ffmpeg(*, duration: str | None = "100.0", silent: bool = False,
                  drop_start: str | None = None, cut_nothing: bool = False):
    """ffmpeg that fails the way a TIMEOUT does — indistinguishable, to the
    code, from a clip it cannot decode."""
    async def run(args, timeout_seconds, data):
        if args[0] == "ffprobe":
            return (0, duration.encode(), b"") if duration else (None, b"", b"")
        if cut_nothing:
            return None, b"", b""
        start = args[args.index("-ss") + 1]
        if drop_start is not None and start == drop_start:
            return None, b"", b""
        if silent and "-c:a" in args:
            return None, b"", b""
        return 0, f"window@{start}".encode(), b""
    return run
