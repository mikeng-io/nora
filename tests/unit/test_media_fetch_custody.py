from __future__ import annotations

from pathlib import Path

import pytest

from nora.agent.egress import scan_identifiers
from nora.agent.tool_deps import (
    MediaDeps,
    ToolCollaborators,
)
from nora.agent.toolkit.files import _MEDIA_READING_NOTE
from nora.domain.media_join import MediaJoin
from nora.infra.vision import VisionCache
from nora.obs.metrics import Metrics
from nora.testing import (
    FakeMediaObjectStore,
)
from tests.builders import HONG_KONG
from tests.media_fetch_helpers import (
    _DASHES,
    PNG_SHA,
    _append_image,
    _cached_build,
    _call,
    _comprehended,
    _fake_download,
    _ffmpeg,
    _flaky_ffmpeg,
    _video_download,
    _WindowVision,
)
from tests.media_fetch_helpers import (
    wiring as wiring,
)


async def test_layer_1_asks_nothing_and_so_carries_no_frame(wiring):
    """The control: the ordinary path makes no model call at all, so there is
    no prompt to frame. Without this, the assertion above could be satisfied by
    a build that framed every call including the ones that never happen."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    index = FakeMediaObjectStore([_comprehended(PNG_SHA)])

    await _call(wiring["build"](media_store=index), code=PNG_SHA[:6])

    assert wiring["vision"].prompts == []

async def test_a_describer_that_raises_on_a_clip_is_wrapped_not_propagated(
    wiring, monkeypatch,
):
    """**A describe that raises on the chunked branch.** `_ask` returns `None`
    when `describe` raises. The image branch and the ffmpeg-degrade branch check
    for `None`; the chunked branch must too, or dereferencing `result.available`
    raises:

        AttributeError: 'NoneType' object has no attribute 'available'

    `nora/agent/ports.py` says exceptions propagate out of `_validated`, so that
    would reach the agent loop. The existing pin
    (`test_a_describe_that_raises_is_wrapped_not_propagated`) uses a PNG and
    never enters this branch.

    A window whose describer blew up is a window nothing read, so it takes the
    same gap marker as one the model refused — and every window failing that
    way is `unavailable`, never a description of a clip nothing saw."""
    from nora.infra.vision import preprocess as _pre

    class _Explodes:
        calls = 0

        async def describe(self, **kw):
            _Explodes.calls += 1
            raise RuntimeError("gateway on fire")

    await _append_image(
        wiring["store"], conversation_id="g1", sha256=PNG_SHA,
        media_type="video/mp4",
    )
    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("180.0"))
    tool = wiring["build"](
        vision_source=_Explodes(),
        describe_models={"video": "test/video-model"},
        media_store=FakeMediaObjectStore(),
    )

    out = await _call(tool, code=PNG_SHA[:6])

    assert out["status"] == "unavailable"
    assert _Explodes.calls == 6, "all windows were attempted"

async def test_a_second_look_at_a_capped_clip_still_admits_what_it_missed(
    wiring, monkeypatch,
):
    """**A chunked video description never enters the byte-keyed `VisionCache`.** Cached without its
    coverage sentence and served verbatim, the first call on a twenty-minute
    clip would say «…I have not seen the rest» and the second would return the
    ten-window run and nothing else. Layer 1 masks it whenever a comprehension
    row exists; the exposure is `comprehension = false` (documented and
    supported), a URL fetch, and any clip whose comprehension failed or has not
    run yet.

    Caching it WITH the caveat is worse, not better: raise `chunk_max` and a
    stale «I have not seen the rest» is served from the durable table forever
    about a clip that is now read whole. A caveat is a function of (bytes,
    chunk geometry) and the cache is keyed on bytes, so the geometry-dependent
    modality opts out of the cache entirely — the same call layer 2 makes."""
    from nora.infra.vision import preprocess as _pre

    vision = _WindowVision()
    cache = VisionCache()
    await _append_image(
        wiring["store"], conversation_id="g1", sha256=PNG_SHA,
        media_type="video/mp4",
    )
    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("1200.0"))
    tool = wiring["build"](
        vision_source=vision, vision_cache=cache,
        describe_models={"video": "test/video-model"},
        media_store=FakeMediaObjectStore(),
    )

    first = await _call(tool, code=PNG_SHA[:6])
    second = await _call(tool, code=PNG_SHA[:6])

    assert "have not seen the rest" in first["description"]
    assert "have not seen the rest" in second["description"], (
        "the second look served a cached run with its caveat stripped off"
    )
    assert len(cache) == 0, "a geometry-dependent read is never cached"

async def test_a_still_is_still_cached(wiring):
    """The control for the exclusion above: an image's description IS a pure
    function of its bytes, so it caches — the second
    look makes no model call."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    cache = VisionCache()
    tool = wiring["build"](vision_cache=cache, media_store=FakeMediaObjectStore())

    await _call(tool, code=PNG_SHA[:6])
    await _call(tool, code=PNG_SHA[:6])

    assert wiring["vision"].calls == 1
    assert len(cache) == 1

async def test_layer_1_carries_the_caveat_too(wiring):
    """The stored reading is what `media_fetch` serves when a comprehension
    exists, and «what this read did not see» is not a rendering detail — an
    answer about half a clip is as wrong here as in a transcript."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    index = FakeMediaObjectStore([_comprehended(
        PNG_SHA,
        provenance={"media_caveat": "(I only watched the first 4 of them.)"},
    )])

    out = await _call(wiring["build"](media_store=index), code=PNG_SHA[:6])

    assert out["status"] == "ok"
    assert "I only watched the first 4" in out["description"]
    assert wiring["vision"].calls == 0

async def test_transcript_read_renders_media_the_way_the_prefill_does(wiring):
    """**The transcript this tool builds carries the description.** The prefill
    joins media custody, so the identical blob renders
    `[image a3f2c1: a plate of noodles - …]` inside `<transcript>`; a path
    without that join would render `[image a3f2c1]` with nothing after it in the
    tool result — IN THE SAME PROMPT. That is the disagreeing-renderers bug this
    tool's own comments say it exists not to reproduce, and it is worse than a
    name: a bare handle reads as «nobody has looked at this», which is a claim
    about the record."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    index = FakeMediaObjectStore([_comprehended(PNG_SHA)])
    join = MediaJoin(store=index, screen=scan_identifiers, metrics=Metrics())
    tools = wiring["build_all"](media_join=join)

    out = await tools["transcript_read"]._tool_func(limit=10)

    bodies = [m["body"] for m in out["messages"]]
    assert bodies, "the window must actually hold the row"
    assert any("a red square" in (b or "") for b in bodies), (
        f"transcript_read handed back a bare handle the prefill had just "
        f"rendered with its comprehension: {bodies}"
    )

async def test_transcript_read_with_no_join_wired_renders_the_stored_body(
    wiring,
):
    """The inert control — and the proof that the assertion above is about the
    JOIN rather than about something the store already did."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    tools = wiring["build_all"](media_join=None)

    out = await tools["transcript_read"]._tool_func(limit=10)

    bodies = [m["body"] for m in out["messages"]]
    assert any(f"[image {PNG_SHA[:6]}]" == (b or "") for b in bodies)

async def test_a_question_carrying_an_identifier_never_reaches_the_provider(
    wiring,
):
    """**Layer 2's question is an ARGUMENT to a third party.**
    `nora/agent/egress.py` names one as never safe, and `web_search` screens its
    query before the call for exactly that reason; two egress points in one
    process with two different rules is how the next contributor learns the
    wrong precedent.

    What it buys is narrow and worth stating: the media bytes reach that
    provider on every read anyway, so the screen adds nothing for an identifier
    that is IN the picture. It protects one that is in the CONVERSATION and not
    in the media — a photo of a business card and a question Nora composed from
    the chat text around it.

    Asserted on the PROMPT that reached the vision seam, not on a call count.
    A count says a call did not happen; only the prompt says the number was not
    in it, and that distinction is what made the `_QUERY_FRAME` guard real."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    index = FakeMediaObjectStore([_comprehended(PNG_SHA)])

    out = await _call(
        wiring["build"](media_store=index), code=PNG_SHA[:6],
        question="confirm the number +85290000101 on it",
    )

    assert out["status"] == "nothing_found"
    assert wiring["vision"].prompts == [], "the question reached the provider"
    assert "85290000101" not in repr(out), (
        "the refusal echoed the value back — the leak one surface over"
    )
    assert wiring["metrics"].get("nora_egress_blocks_total", kind="phone") == 1

async def test_an_ordinary_question_still_reaches_the_provider_whole(wiring):
    """THE POSITIVE CONTROL, and it is the assertion that stops the screen from
    being a refusal of everything: the question is not stripped, not rewritten,
    and arrives inside the authored frame exactly as asked."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    index = FakeMediaObjectStore([_comprehended(PNG_SHA)])

    out = await _call(
        wiring["build"](media_store=index), code=PNG_SHA[:6],
        question="what colour is the car behind the sign",
    )

    assert out["status"] == "ok"
    assert wiring["vision"].prompts[-1].endswith(
        "what colour is the car behind the sign")

async def test_a_screened_question_is_refused_rather_than_stripped(wiring):
    """Silently dropping the identifier and calling anyway would answer a
    question she did not ask, about bytes she cannot re-check — and she would
    report the answer as though it were the answer to hers."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    index = FakeMediaObjectStore([_comprehended(PNG_SHA)])

    out = await _call(
        wiring["build"](media_store=index), code=PNG_SHA[:6],
        question="is +85290000101 the number on the card",
    )

    assert out["status"] == "nothing_found"
    assert "description" not in out, "a stripped question was answered anyway"

async def test_every_non_ok_status_carries_a_note(wiring, monkeypatch):
    """The description only NAMES the statuses (); what to say for
    each is the result's `note`. Every non-ok path is driven here, so a path
    that loses its note (the reporting rule for that status) goes red."""
    async def dead_download(url: str) -> tuple[bytes, str]:
        return b"", ""

    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", dead_download)
    a, b = "abcdef" + "0" * 58, "abcdef" + "1" * 58
    await _append_image(wiring["store"], conversation_id="g1", sha256=a, ts=100)
    await _append_image(wiring["store"], conversation_id="g1", sha256=b, ts=101)
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA, ts=102)
    await _append_image(wiring["store"], conversation_id="g1", sha256="c" * 64,
                        media_type="application/pdf", ts=103)
    await _append_image(wiring["store"], conversation_id="g1", sha256="d" * 64, ts=104)
    build = wiring["build"]
    cases = {
        "unavailable/unwired": (build(blob_store=None), {"code": PNG_SHA[:6]}),
        "unavailable/download": (build(), {"url": "https://x.com/dead.jpg"}),
        "unavailable/blob": (build(), {"code": "d" * 6}),
        "unavailable/no_describer": (build(describe_models={}), {"code": PNG_SHA[:6]}),
        "nothing_found/no_target": (build(), {}),
        "nothing_found/identifier": (build(), {"code": PNG_SHA[:6],
                                               "question": "is +85290000101 on it"}),
        "nothing_found/url_identifier": (build(), {"url": "https://x.com/?n=%2B85212345678"}),
        "nothing_found/not_a_url": (build(), {"url": "file:///etc/passwd"}),
        "nothing_found/no_handle": (build(), {"code": "[image]"}),
        "nothing_found/no_match": (build(), {"code": "eeeeee"}),
        "ambiguous": (build(), {"code": "abcdef"}),
        "not_an_image": (build(), {"code": "c" * 6}),
    }
    for case, (tool, kwargs) in cases.items():
        out = await _call(tool, **kwargs)
        assert out["status"] == case.split("/")[0], (case, out)
        assert isinstance(out.get("note"), str) and out["note"].strip(), case
        assert not any(d in out["note"] for d in _DASHES), case

    wiring["vision"].available = False
    out = await _call(build(), code=PNG_SHA[:6])
    assert out["status"] == "unavailable" and out["note"].strip()
    assert not any(d in out["note"] for d in _DASHES)

async def test_an_ok_note_rides_only_with_a_description(wiring):
    """The framing that left the description (a vision model's notes on
    somebody else's media, how it looks and not fact) arrives with the
    `description` it is about. A withheld serve has no description, so it
    carries its own note and not this one."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    out = await _call(wiring["build"](), code=PNG_SHA[:6])
    assert out["status"] == "ok" and "description" in out
    assert out["note"] == _MEDIA_READING_NOTE
    assert "not as fact" in out["note"]
    assert not any(d in out["note"] for d in _DASHES)

    wiring["vision"].description = "A contact card for +85290000101."
    withheld = await _call(wiring["build"](vision_cache=VisionCache()), code=PNG_SHA[:6])
    assert withheld.get("withheld") is True and "description" not in withheld
    assert "not as fact" not in withheld["note"]

def test_the_reading_note_says_what_she_is_reading_and_never_asks_for_a_report():
    """The note says what the reading IS (notes for her, so she sees it too) and
    that the sender has usually seen the thing; the hedge stays. It must not
    tell her to «Report it as what it looks like», which makes a tagged answer
    about shared media translate the reading back, item by item, to the person
    who sent it. Reverting the note reddens this."""
    note = _MEDIA_READING_NOTE
    assert "report" not in note.lower()
    assert "so you can see it too" in note
    assert "has usually seen the thing itself" in note
    assert "not as fact" in note
    assert not any(d in note for d in _DASHES)

async def test_a_second_look_at_the_same_url_clip_makes_no_model_call(
    wiring, monkeypatch,
):
    """An Instagram story by URL, one 90 s window: a repeat ask is not re-read
    in full."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("15.0"))
    _video_download(monkeypatch)
    vision, readings = _WindowVision(answers=["a story at the beach"]), FakeVideoReadingStore()
    def build():
        return wiring["build"](
            vision_source=vision, describe_models={"video": "mimo-v2.6-flash"},
            video_readings=readings,
        )

    first = await _call(build(), url="https://cdn.example/story.mp4")
    second = await _call(build(), url="https://cdn.example/story.mp4")

    assert first["status"] == second["status"] == "ok"
    assert second["description"] == first["description"]
    assert len(vision.calls) == 1, "the second look is served from the cache"

async def test_a_room_clip_with_no_ingest_reading_is_cached_too(wiring, monkeypatch):
    """The other half: a clip the room holds, whose automatic comprehension
    never landed (off, failed, or not finished) — layer 1 misses, and without
    this every ask re-read it."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("100.0"))
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA,
                        media_type="video/mp4")
    vision, readings = _WindowVision(), FakeVideoReadingStore()
    def build():
        return wiring["build"](
            vision_source=vision, describe_models={"video": "mimo-v2.6-flash"},
            media_store=FakeMediaObjectStore(), video_readings=readings,
        )

    await _call(build(), code=PNG_SHA[:6])
    again = await _call(build(), code=PNG_SHA[:6])

    assert again["status"] == "ok"
    assert len(vision.calls) == 4, "four windows read ONCE, not twice"

async def test_a_raised_chunk_ceiling_misses_and_reads_again(wiring, monkeypatch):
    """The stale-caveat trap: a reading cut short by `chunk_max` must not be
    served after the ceiling is raised — the geometry is in the key."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("300.0"))
    _video_download(monkeypatch)
    vision, readings = _WindowVision(), FakeVideoReadingStore()

    capped = await _call(wiring["build"](
        vision_source=vision, describe_models={"video": "mimo-v2.6-flash"},
        video_readings=readings, video_max_chunks=2,
    ), url="https://cdn.example/long.mp4")
    whole = await _call(wiring["build"](
        vision_source=vision, describe_models={"video": "mimo-v2.6-flash"},
        video_readings=readings, video_max_chunks=10,
    ), url="https://cdn.example/long.mp4")

    assert "have not seen the rest" in capped["description"]
    assert "have not seen the rest" not in whole["description"]
    assert len(vision.calls) == 2 + 10, "the raised ceiling re-read the clip"

async def test_a_cached_partial_read_still_says_what_it_missed(wiring, monkeypatch):
    """The caveat is stored WITH the reading, so a hit cannot come apart from
    it — the other half of what the sha256 cache got wrong."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("300.0"))
    _video_download(monkeypatch)
    vision, readings = _WindowVision(), FakeVideoReadingStore()
    def build():
        return wiring["build"](
            vision_source=vision, describe_models={"video": "mimo-v2.6-flash"},
            video_readings=readings, video_max_chunks=2,
        )

    await _call(build(), url="https://cdn.example/long.mp4")
    hit = await _call(build(), url="https://cdn.example/long.mp4")

    assert len(vision.calls) == 2
    assert "have not seen the rest" in hit["description"]

async def test_a_window_the_model_refused_is_not_frozen_into_the_cache(
    wiring, monkeypatch,
):
    """A timed-out window is a fact about THAT attempt, not the clip: caching
    its caveat would serve «I missed 1:30-3:00» forever. So a read the model
    shortened is not stored, and the next ask tries again."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("100.0"))
    _video_download(monkeypatch)
    vision = _WindowVision(answers=["the first window", ""])  # second times out
    readings = FakeVideoReadingStore()
    def build():
        return wiring["build"](
            vision_source=vision, describe_models={"video": "mimo-v2.6-flash"},
            video_readings=readings,
        )

    await _call(build(), url="https://cdn.example/clip.mp4")

    assert readings.readings == {}, "a model-shortened read must not be cached"

async def test_a_question_about_a_clip_reads_and_writes_no_cache(wiring, monkeypatch):
    """Layer 2's rule: an answer to a question is a function of (bytes,
    question), so it neither comes from nor goes into a cache keyed without it."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("15.0"))
    _video_download(monkeypatch)
    readings = FakeVideoReadingStore()

    await _call(wiring["build"](
        vision_source=_WindowVision(), describe_models={"video": "mimo-v2.6-flash"},
        video_readings=readings,
    ), url="https://cdn.example/story.mp4", question="what colour is her shirt?")

    assert readings.gets == [] and readings.puts == []

def test_the_video_reading_cache_is_wired_from_composition_to_the_tool():
    """Two joints no behavioural test above reaches: composition must hand the
    registry a DURABLE store (not None, which silently leaves every video
    uncached), and the registry must forward it to `media_fetch`. Read from
    source, because a test that built its own registry would be true by
    construction."""
    from nora.agent.registry import ToolRegistry

    root = Path(__file__).resolve().parents[2]
    composition = (root / "nora" / "app" / "composition_agent.py").read_text()
    assert "video_readings=SqlVideoReadingStore(engine)" in composition
    sentinel = object()
    registry = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(media=MediaDeps(video_readings=sentinel)),
            )
    assert registry._deps.media.video_readings is sentinel

@pytest.mark.parametrize("change", [
    "model", "provider", "chunk_seconds", "prompt", "encode", "reasoning_effort",
])
async def test_changing_any_input_of_a_reading_misses_the_cache(
    wiring, monkeypatch, change,
):
    """Each input the key claims, at the TOOL — where the key is built — not
    only at the store. A key that dropped one of these served a reading of a
    view that no longer exists: the same model name through OmniRoute answers
    «I cannot see any video» as a 200, and a new prompt or encode is a new
    view of the clip."""
    from nora.infra.vision import preprocess as _pre
    from nora.media.adapters.tools import fetch as tools_module
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("15.0"))
    _video_download(monkeypatch)
    vision, readings = _WindowVision(), FakeVideoReadingStore()
    vision.reasoning_effort = "low"
    build = _cached_build(wiring, vision, readings)

    await _call(build(), url="https://cdn.example/story.mp4")
    assert len(vision.calls) == 1

    changed = {}
    if change == "model":
        changed = {"describe_models": {"video": "k3-256k"}}
    elif change == "provider":
        changed = {"describe_providers": {"video": "kimi"}}
    elif change == "chunk_seconds":
        changed = {"video_chunk_seconds": 60}
    elif change == "prompt":
        monkeypatch.setitem(tools_module.DESCRIBE_PROMPTS, "video", "Say what you see.")
    elif change == "encode":
        monkeypatch.setattr(tools_module, "video_encode_signature", lambda: "-crf 18")
    elif change == "reasoning_effort":
        vision.reasoning_effort = "high"

    await _call(build(**changed), url="https://cdn.example/story.mp4")
    assert len(vision.calls) == 2, f"a changed {change} must read the clip again"

async def test_a_cached_reading_is_screened_on_every_serve(wiring, monkeypatch):
    """Rule 6: a hit is served through `_serve_media`, so the identifier screen
    runs on it exactly as on a fresh read — the cache stores the RAW reading."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("15.0"))
    _video_download(monkeypatch)
    uuid = "12345678-1234-1234-1234-1234567890ab"
    vision = _WindowVision(answers=[f"a screen showing id {uuid}"])
    build = _cached_build(wiring, vision, FakeVideoReadingStore())

    await _call(build(), url="https://cdn.example/story.mp4")
    hit = await _call(build(), url="https://cdn.example/story.mp4")

    assert len(vision.calls) == 1, "the second serve is a cache hit"
    assert hit.get("withheld") is True
    assert uuid not in repr(hit)

async def test_a_reading_store_that_raises_is_a_miss_not_a_failure(
    wiring, monkeypatch,
):
    """Rule 7: the cache degrades to a re-read; it never reaches the loop."""
    from nora.infra.vision import preprocess as _pre

    class _Down:
        async def get(self, *, key):
            raise ConnectionError("db down")

        async def put(self, *, key, reading):
            raise ConnectionError("db down")

    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("15.0"))
    _video_download(monkeypatch)
    vision = _WindowVision()
    out = await _call(_cached_build(wiring, vision, _Down())(),
                      url="https://cdn.example/story.mp4")
    assert out["status"] == "ok"
    assert len(vision.calls) == 1

@pytest.mark.parametrize("failure", ["silent", "unmeasured", "dropped", "single_view"])
async def test_a_read_of_a_degraded_cut_is_served_but_never_cached(
    wiring, monkeypatch, failure,
):
    """A timed-out ffmpeg looks exactly like a real refusal,
    so any cut that is not the one these bytes always produce is NOT cached —
    or a transient hiccup is frozen in for good. The worst case is `silent`:
    the audible encode timed out, the silent retry worked, and the reading of
    the picture alone would be served forever under a key that promises
    sound."""
    from nora.infra.vision import preprocess as _pre
    from nora.testing import FakeVideoReadingStore

    ffmpeg = {
        "silent": _flaky_ffmpeg(silent=True),
        "unmeasured": _flaky_ffmpeg(duration=None),
        "dropped": _flaky_ffmpeg(drop_start="90.000"),
        "single_view": _flaky_ffmpeg(cut_nothing=True),
    }[failure]
    monkeypatch.setattr(_pre, "_run_video", ffmpeg)
    _video_download(monkeypatch)
    readings = FakeVideoReadingStore()

    out = await _call(_cached_build(wiring, _WindowVision(), readings)(),
                      url="https://cdn.example/clip.mp4")

    assert out["status"] == "ok", "a degraded read is still an answer"
    assert readings.readings == {}, f"a {failure} cut must not be cached"

async def test_a_room_clips_stored_comprehension_is_served_before_the_cache(
    wiring, monkeypatch,
):
    """Rule 5: layer 1 comes first — a clip the room holds and ingest has read
    is answered from `media_objects` without touching the reading cache."""
    from nora.testing import FakeVideoReadingStore

    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA,
                        media_type="video/mp4")
    media_store = FakeMediaObjectStore()
    await media_store.comprehend(
        sha256=PNG_SHA, title="a dog at the beach", description="a dog runs",
        content="0:00 — a dog runs along the sand", model="mimo-v2.6-flash",
    )
    vision, readings = _WindowVision(), FakeVideoReadingStore()

    out = await _call(_cached_build(wiring, vision, readings, media_store=media_store)(),
                      code=PNG_SHA[:6])

    assert out["status"] == "ok"
    assert vision.calls == [] and readings.gets == []

async def test_an_instagram_look_keeps_the_clip_whose_code_re_reads_it(
    wiring, monkeypatch,
):
    """The reel incident's follow-up, end to end: a look issued by `social_fetch` holds the
    item's bytes and its answer carries the `code` that survives the expiring, un-typeable
    signed url."""
    from nora.agent.toolkit.media import _MEDIA_READ
    from nora.domain.turn_deadline import look_deadline
    from nora.infra.social.readings import VIDEO_ITEM_TIMEOUT_SECONDS
    from nora.infra.vision import preprocess as _pre

    vision = _WindowVision(
        answers=["", "the tail", "the opening", "again@0", "again@30"])
    await _fake_download(monkeypatch, data=b"clip-bytes", media_type="video/mp4")
    monkeypatch.setattr(_pre, "_run_video", _ffmpeg("39.264"))
    index = FakeMediaObjectStore([])
    tool = wiring["build"](
        vision_source=vision, describe_models={"video": "test/video-model"},
        media_store=index)

    token = _MEDIA_READ.set(("social_fetch", True))
    try:
        # The envelope `read_view` wraps the automatic look in — its allowance
        # is the budget the read spends a timed-out window's recovery from.
        with look_deadline(VIDEO_ITEM_TIMEOUT_SECONDS):
            out = await _call(tool, url="https://cdn.example/reel.mp4")
    finally:
        _MEDIA_READ.reset(token)

    assert out["status"] == "ok"
    assert out["code"], "the held item hands back its stable code"
    assert "the opening" in out["description"]
    assert "the tail" in out["description"]
    assert "could not be read" not in out["description"]
    assert vision.calls == [
        b"window@0.000", b"window@30.000", b"window@0.000"], (
        "the timed-out opening was owed its one recovery attempt inside the "
        "look's own allowance; the answered tail was never re-asked")
    assert index.saved and index.saved[0].source == "fetched"
    assert index.saved[0].provenance["url"] == "https://cdn.example/reel.mp4"

    again = await _call(tool, code=out["code"])
    assert again["status"] == "ok"
    assert "again@0" in again["description"]
    assert "again@30" in again["description"]
    assert "could not watch" not in again["description"]

    elsewhere = wiring["build_all"](media_store=index, conversation_id="g2")
    nope = await _call(elsewhere["media_fetch"], code=out["code"])
    assert nope["status"] == "nothing_found", (
        "a code born in another room resolves to nothing — the boundary is "
        "the same one a kept picture already lives behind"
    )
