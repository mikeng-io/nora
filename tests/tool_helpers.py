from pathlib import Path

import pytest

from nora.agent.catalog.groups import (
    NATIVE_TOOL_BUDGETS,
)
from nora.agent.guards import Deliverer
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.doctrine.loader import DoctrineStore
from nora.domain.media import GifCandidate, MediaBlob, MediaObject
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.ports import ImageResult, OutboundAttachment, SendResult
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.record_store import SqlRecordStore
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import Conversation, Policy
from nora.testing import (
    FakeBlobStore,
    FakeMediaObjectStore,
    FakeRosterSource,
)
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.test_doctrine_loader import write

TARGET = ConversationTarget("signal", "g1", "group")


@pytest.fixture
def wiring_with(wiring):
    """Rebuild the tool set with one extra collaborator, reusing everything
    `wiring` already stood up.

    A separate fixture rather than parameters on `wiring`, because the point
    of `wiring` is the DEFAULT production shape — the one where a collaborator
    is absent — and several tests below depend on that being what they get.
    """
    def _build(
        *,
        collaborators: ToolCollaborators | None = None,
        transcript=None,
    ):
        collabs = collaborators if collaborators is not None else ToolCollaborators()
        runtime = collabs.runtime
        if not runtime.display_name or runtime.unit_for is None:
            from dataclasses import replace

            runtime = replace(
                runtime,
                display_name=runtime.display_name or "Nora",
                unit_for=runtime.unit_for or (lambda *_a: "ws-main"),
            )
            collabs = replace(collabs, runtime=runtime)
        tools = build_tools(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=wiring["store"],
                    conversation_id="g1",
                    conversation_type="group",
                    persons=wiring["persons"],
                    deliverer=wiring["deliverer"],
                    metrics=wiring["metrics"],
                    room=wiring["room"],
                    question="who is here",
                    context_window=40,
                    transcript=transcript,
                ),
                collaborators=collabs,
            ),
        )
        return {t.tool_name: t for t in tools}

    return _build


@pytest.fixture
async def wiring(record_pg_url, tmp_path):
    store = SqlRecordStore(create_sql_engine(record_pg_url))
    for i in range(3):
        await store.append(message=NormalizedMessage("signal", "g1", "group", "+852111",
                                                      "Miles", i, f"m{i}", {}))
    # A second, unrelated conversation with its own rows — the cross-group
    # leak probe needs a real second group to prove transcript_read
    # cannot be steered into it by a model-supplied conversation_id.
    for i in range(3):
        await store.append(message=NormalizedMessage("signal", "g2", "group", "+852222",
                                                      "Alice", i, f"secret{i}", {}))
    persons_file = tmp_path / "identity.toml"
    persons_file.write_text(
        "[persons.miles]\nname = \"Miles\"\n[[persons.miles.signal]]\nphone = \"+852111\"\n"
    )
    pdir = tmp_path / "doctrine"
    pdir.mkdir()
    write(pdir, "identity.md", name="soul", order=10, body="You are Nora.")
    doctrine = DoctrineStore(pdir, canary="C", metrics=Metrics()).get()
    sink = SinkSender()
    deliverer = Deliverer(store=store, adapter=sink, target=TARGET, doctrine=doctrine,
                          canary="C", tag_id="t1", nora_sender_id="nora",
                          message_cap=NATIVE_TOOL_BUDGETS["message_send"],
                          audience="tag", metrics=Metrics())
    metrics = Metrics()
    persons = load_persons(persons_file)
    # No roster source: this fixture is about the tools that do not need one.
    # `Room` reports that as UNAVAILABLE, never as an empty room —
    # tests/test_room_tools.py is where the three room-scoped tools are
    # exercised against a real roster.
    room = Room(platform="signal", conversation_id="g1", roster_source=None, persons=persons)
    tools = build_tools(
                deps=ToolDeps(
                    zone=HONG_KONG,
                    turn=TurnDeps(
                        store=store,
                        conversation_id="g1",
                        conversation_type="group",
                        persons=persons,
                        deliverer=deliverer,
                        metrics=metrics,
                        room=room,
                        question="who is here",
                        context_window=40,
                    ),
                    collaborators=ToolCollaborators(runtime=RuntimeDeps(display_name="Nora")),
                ),
            )
    try:
        yield {"tools": {t.tool_name: t for t in tools}, "sink": sink,
               "deliverer": deliverer, "store": store, "metrics": metrics,
               "persons": persons, "room": room, "doctrine": doctrine}
    finally:
        await store.aclose()


_DOCTRINE = Path(__file__).resolve().parents[1] / "nora" / "doctrine"

# Map doctrine names to scope folders.
_DOCTRINE_SCOPE_FOLDER = {
    "identity": "core", "constraints": "core",
    "voice": "rooms", "conduct": "rooms",
    "reaction": "instruments",
}


def _flat(name: str) -> str:
    folder = _DOCTRINE_SCOPE_FOLDER[name]
    return " ".join((_DOCTRINE / folder / f"{name}.md").read_text().split())


def _watch_transcript_limits(store, monkeypatch):
    seen = []
    recent, before = store.recent, store.recent_before

    async def spy(*, conversation_id, limit, before_ts=None, as_of_ms=None):
        seen.append(limit)
        if before_ts is None:
            return await recent(conversation_id=conversation_id, limit=limit, as_of_ms=as_of_ms)
        return await before(conversation_id=conversation_id, before_ts=before_ts,
                            limit=limit, as_of_ms=as_of_ms)

    monkeypatch.setattr(store, "recent", spy)
    monkeypatch.setattr(store, "recent_before", spy)
    return seen


JORDAN_ACI = "b9f1c2de-4a55-4c1e-9a77-0c1d2e3f4a5b"
OTHER_ACI = "0f8ab3c1-7d22-4e10-8b41-9c5e6f7a8b90"


# ---- every tool call is counted, by outcome ---------------------------------


# ---- calculate ---------------------------------------------------------------
#
# The evaluator itself is exercised in tests/unit/test_arithmetic.py. What is
# asserted here is only what the TOOL adds: the wiring, the counter, and the two
# things the tool is responsible for that the pure function is not.


async def _call(tool, **kwargs):
    """Invoke the underlying function of a @tool-decorated closure."""
    return await tool._tool_func(**kwargs)


class _GifSource:
    candidate = GifCandidate("giphy", "happy-1", "Happy dance", "A person dances happily",
                             ("happy", "dance"), "g")

    def __init__(self, *, attachment: OutboundAttachment | None = None) -> None:
        self.attachment = attachment or OutboundAttachment(b"GIF89a", "image/gif", "reaction.gif")
        self.queries: list[str] = []

    async def search(self, *, query: str) -> tuple[GifCandidate, ...]:
        self.queries.append(query)
        return (self.candidate,)

    async def fetch(self, *, candidate: GifCandidate) -> OutboundAttachment | None:
        return self.attachment if candidate == self.candidate else None


# ---- the reaction picker on reply_send (nora/agent/reaction.py) -----------


class _Picker:
    """Stands in for `ReactionPicker`: answers from a script, counts asks."""

    def __init__(self, reaction=None) -> None:
        self.reaction = reaction
        self.asked: list[str] = []
        self.recent: list[str] = []

    async def pick(self, *, recent: str, reply: str):
        self.asked.append(reply)
        self.recent.append(recent)
        return self.reaction


def _nod(mode: str):
    from nora.agent.reaction import Reaction
    return Reaction(mode=mode, query="dog nodding", candidate=_GifSource.candidate,
                    attachment=_GifSource().attachment)


class _NoAttachmentsSink(SinkSender):
    """A platform that refuses any send carrying an attachment."""

    async def send(self, target, text, mentions=(), styles=(), preview=None,
                   attachments=(), quote=None):
        if attachments:
            return SendResult(ok=False, timestamp=None)
        return await super().send(target, text, mentions, styles, preview, attachments, quote)


# ---- image_create -------------------------


class _ImageGenerator:
    """Fake ImageGenerator for tool-layer tests."""

    def __init__(self, result: ImageResult | None = None):
        self.result = result or ImageResult(
            status="ok", artifact="data:image/png;base64,AA==", provider="xai",
            raw=b"AA", media_type="image/png",
        )
        self.calls: list[dict] = []

    #: Three, deliberately NOT any real provider's limit (xAI 5, Codex 16), so a
    #: test that passes against this fake cannot be reading a vendor constant.
    max_reference_images = 3

    async def generate(self, **kwargs) -> ImageResult:
        self.calls.append(kwargs)
        return self.result


def library_memory() -> MemoryDeps:
    """The one listed room, g1, so that the library can ask who may know a row made there."""
    room = Conversation("signal", frozenset({"g1"}), frozenset({"miles"}), primary_id="g1",
                        unit="ws-main")
    policy = Policy((room,), _by_id={("signal", "g1"): room}, _primary="ws-main")
    return MemoryDeps(lineage=LineagePolicy.from_policy(policy))


def library_room(wiring) -> Room:
    """g1 with its member list read: Miles is there, and nobody else."""
    return Room(platform="signal", conversation_id="g1", persons=wiring["persons"],
                roster_source=FakeRosterSource(groups={"g1": (frozenset({"+852111"}),)}))


def _with_image_tools(
    wiring, *, generator=None, refs_allowed=False, media_store=None, blob_store=None
):
    return {
        tool.tool_name: tool
        for tool in build_tools(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=wiring["store"],
                    conversation_id="g1",
                    conversation_type="group",
                    persons=wiring["persons"],
                    deliverer=wiring["deliverer"],
                    metrics=wiring["metrics"],
                    room=library_room(wiring),
                ),
                collaborators=ToolCollaborators(
                    memory=library_memory(),
                    media=MediaDeps(
                        image_generator=generator,
                        image_refs_allowed=refs_allowed,
                        media_store=media_store,
                        blob_store=blob_store,
                    ),
                ),
            ),
        )
    }


# ---- media_search / media_send -------------------------------------------


def _make_image(
    sha256: str = "aabbccddeeff00112233445566778899" * 2,
    prompt: str = "a cat",
    source: str = "generated",
) -> MediaObject:
    return MediaObject(
        sha256=sha256, media_type="image/png", size=4, source=source,
        description=prompt,
        provenance={
            "prompt": prompt, "title": prompt[:80], "description": prompt,
            "provider": "xai", "model": "grok-imagine-image",
            "platform": "signal", "conversation_id": "g1",
        },
        created_at_ms=1_700_000_000_000,
    )


async def _held_image_tools(wiring, generator, *codes):
    blobs = FakeBlobStore()
    for code in codes:
        sha = code + "0" * 58
        blobs.blobs[sha] = code.encode()
        await wiring["store"].append(message=NormalizedMessage(
            "signal", "g1", "group", "+852111", "Miles", 10, f"[image {code}]", {},
            media_blobs=(MediaBlob(sha256=sha, media_type="image/png", size=len(code)),),
        ))
    return _with_image_tools(wiring, generator=generator, refs_allowed=True, blob_store=blobs)


# ---- ADR 0015 §3: how to report a status rides in the result ---------------
# image_create, media_search, media_send, gif_search and media_send name their
# statuses in the description; what to say for each is the result's `note`.

_DASHES = ("—", "–")


def _assert_noted(case: str, out: dict, status: str) -> None:
    assert out["status"] == status, (case, out)
    assert isinstance(out.get("note"), str) and out["note"].strip(), case
    assert not any(d in out["note"] for d in _DASHES), case


def _deliverer(wiring, *, adapter=None, send_permitted: bool = True) -> Deliverer:
    """A deliverer that holds every send (`send_permitted=False`, the review
    mode) or one over an adapter that refuses attachments."""
    return Deliverer(
        store=wiring["store"], adapter=adapter or SinkSender(), target=TARGET,
        doctrine=wiring["doctrine"], canary="C", tag_id="t-noted",
        nora_sender_id="nora", message_cap=NATIVE_TOOL_BUDGETS["message_send"],
        audience="tag", metrics=Metrics(), send_permitted=send_permitted,
    )


def _tools_over(
    wiring,
    deliverer,
    *,
    collaborators: ToolCollaborators | None = None,
    relay_turn: bool = False,
) -> dict:
    return {
        t.tool_name: t
        for t in build_tools(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=wiring["store"],
                    conversation_id="g1",
                    conversation_type="group",
                    persons=wiring["persons"],
                    deliverer=deliverer,
                    metrics=Metrics(),
                    room=wiring["room"],
                    relay_turn=relay_turn,
                ),
                collaborators=collaborators if collaborators is not None else ToolCollaborators(),
            ),
        )
    }


class _RaisingGenerator:
    max_reference_images = 3

    async def generate(self, **kwargs) -> ImageResult:
        raise RuntimeError("provider on fire")


class _BrokenMediaStore(FakeMediaObjectStore):
    async def lookup_search(self, **kwargs):
        raise RuntimeError("index down")

    async def lookup(self, **kwargs):
        raise RuntimeError("index down")

    async def lookup_prefix(self, **kwargs):
        raise RuntimeError("index down")


# A held send and a refusal both return False but have different tool outcomes.


def _held_tools(wiring):
    """The same tool set, over a Deliverer that holds every send."""
    store, doctrine = wiring["store"], wiring["doctrine"]
    held = Deliverer(
        store=store,
        adapter=SinkSender(),
        target=TARGET,
        doctrine=doctrine,
        canary="C",
        tag_id="t-held",
        nora_sender_id="nora",
        message_cap=NATIVE_TOOL_BUDGETS["message_send"],
        audience="summons",
        metrics=Metrics(),
        send_permitted=False,
    )
    tools = build_tools(
        deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=store,
                conversation_id="g1",
                conversation_type="group",
                persons=wiring["persons"],
                deliverer=held,
                metrics=Metrics(),
                room=wiring["room"],
                question="who is here",
                context_window=40,
            ),
            collaborators=ToolCollaborators(runtime=RuntimeDeps(unit_for=lambda *_a: "ws-main")),
        ),
    )
    return {t.tool_name: t for t in tools}, held


# ---- a note title survives the trip through the index -----------------------


class _RecordingRelay:
    """Records every `send` the tool makes, and answers `ok` the way a relay with a room would."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def send(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        return {"status": "ok", "note": "passed on"}
