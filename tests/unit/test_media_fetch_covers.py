from __future__ import annotations

import hashlib
import re

import pytest

from nora.agent.lineage import LineagePolicy
from nora.agent.link_owners import _INSTAGRAM_MOBILE_PAGE_LINK, _INSTAGRAM_PAGE_LINK
from nora.agent.tool_deps import MemoryDeps
from nora.domain.media import MediaObject
from nora.infra.vision import VisionCache
from nora.policy import Conversation, Policy
from nora.testing import (
    FakeMediaDescriptionStore,
    FakeMediaObjectStore,
)
from tests.media_fetch_helpers import (
    _INSTAGRAM_PAGES,
    PNG_SHA,
    RED_PNG,
    _append_image,
    _call,
    _fake_download,
)
from tests.media_fetch_helpers import (
    wiring as wiring,
)


async def test_an_image_in_the_conversation_is_described(wiring):
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    out = await _call(wiring["build"](), code=PNG_SHA[:6])
    assert out["status"] == "ok"
    assert out["description"] == "A red one-pixel square."
    assert out["code"] == PNG_SHA[:6]
    assert wiring["vision"].calls == 1

async def test_a_url_is_downloaded_and_described_like_a_code(wiring, monkeypatch):
    async def fake_download(url: str) -> tuple[bytes, str]:
        assert url == "https://x.com/pic.jpg"
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)
    out = await _call(wiring["build"](), url="https://x.com/pic.jpg")
    assert out["status"] == "ok"
    assert out["description"] == "A red one-pixel square."
    # NO reusable code: URL bytes are never stored in this conversation's
    # media_json, so a code the model could hand back would not resolve on a
    # later call.
    assert out["code"] is None
    assert wiring["vision"].calls == 1

async def test_a_looked_at_web_picture_is_kept_and_gets_a_code(wiring, monkeypatch):
    """The picture Nora chose to look at goes into custody as a `fetched` row
    born in THIS room, so a document's Image can name it."""
    await _fake_download(monkeypatch)
    index = FakeMediaObjectStore([])
    out = await _call(wiring["build"](media_store=index), url="https://x.com/pic.png")
    assert out["status"] == "ok"
    assert out["code"] == PNG_SHA[:6]
    assert "kept" in out["note"]
    row = await index.get(sha256=PNG_SHA)
    assert row is not None and row.source == "fetched"
    assert row.provenance == {
        "url": "https://x.com/pic.png", "platform": "signal", "conversation_id": "g1",
    }
    assert await wiring["blobs"].get(key=PNG_SHA) == RED_PNG

async def test_a_picture_first_indexed_in_another_room_gets_no_code(wiring, monkeypatch):
    """First source wins on a sha256 collision, so the row stays born elsewhere
    and would not resolve here: no code is offered rather than one that lies."""
    await _fake_download(monkeypatch)
    elsewhere = MediaObject(
        sha256=PNG_SHA, media_type="image/png", size=len(RED_PNG), source="generated",
        description="", provenance={"platform": "signal", "conversation_id": "other-room"},
        created_at_ms=1,
    )
    index = FakeMediaObjectStore([elsewhere])
    out = await _call(wiring["build"](media_store=index), url="https://x.com/pic.png")
    assert out["status"] == "ok"
    assert out["code"] is None
    assert "kept" not in out["note"]

async def test_a_kept_picture_is_found_and_sent_only_where_its_room_permits(
    wiring, monkeypatch,
):
    """A `fetched` row is offered by the room it was kept in: a picture kept where Miles talks
    alone is not found or sent where somebody else would see it."""
    await _fake_download(monkeypatch)
    index = FakeMediaObjectStore([])
    rooms = tuple(Conversation("signal", frozenset({key}), people, primary_id=key, unit="ws-main")
                  for key, people in (("g1", frozenset({"miles"})),
                                      ("g2", frozenset({"miles", "somebody-else"}))))
    policy = Policy(rooms, _by_id={("signal", r.primary_id): r for r in rooms},
                    _primary="ws-main")
    memory = MemoryDeps(lineage=LineagePolicy.from_policy(policy))
    mine = wiring["build_all"](media_store=index, memory=memory)
    out = await _call(mine["media_fetch"], url="https://x.com/pic.png")
    assert out["code"] == PNG_SHA[:6]
    assert [r["handle"] for r in (await _call(mine["media_search"], query=""))["results"]] \
        == [PNG_SHA[:6]]

    other = wiring["build_all"](media_store=index, conversation_id="g2", memory=memory)
    assert (await _call(other["media_search"], query="")).get("results", []) == []
    sent = await _call(other["message_send"], media=PNG_SHA[:6])
    assert sent["status"] != "ok"


async def test_a_kept_picture_resolves_by_its_code_in_media_fetch(wiring, monkeypatch):
    """The code the result hands back works for a follow-up look, though a
    kept picture has no message row."""
    await _fake_download(monkeypatch)
    index = FakeMediaObjectStore([])
    tools = wiring["build_all"](media_store=index)
    kept = await _call(tools["media_fetch"], url="https://x.com/pic.png")
    again = await _call(tools["media_fetch"], code=kept["code"], question="what colour")
    assert again["status"] == "ok"
    elsewhere = wiring["build_all"](media_store=index, conversation_id="g2")
    nope = await _call(elsewhere["media_fetch"], code=kept["code"])
    assert nope["status"] == "nothing_found"

async def test_a_picture_type_the_portal_cannot_show_is_not_kept(wiring, monkeypatch):
    await _fake_download(monkeypatch, data=b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                         media_type="image/svg+xml")
    index = FakeMediaObjectStore([])
    out = await _call(wiring["build"](media_store=index), url="https://x.com/p.svg")
    assert out.get("code") is None
    assert await index.get(
        sha256=hashlib.sha256(b"<svg xmlns='http://www.w3.org/2000/svg'/>").hexdigest()
    ) is None

async def test_a_clip_from_a_url_is_kept_and_resolves_by_its_code(wiring, monkeypatch):
    """A looked-at clip is held exactly like a looked-at picture: the `code`
    the answer carries is the stable follow-up handle, because the signed url
    it came from expires — the reel incident's follow-up is by code, never by
    re-typing the link."""
    await _fake_download(monkeypatch, data=b"\x00\x00\x00\x18ftypmp42", media_type="video/mp4")
    index = FakeMediaObjectStore([])
    out = await _call(
        wiring["build"](media_store=index, describe_models={"video": "test/video-model"}),
        url="https://x.com/clip.mp4",
    )
    sha = hashlib.sha256(b"\x00\x00\x00\x18ftypmp42").hexdigest()
    assert out["code"] == sha[:6]
    row = await index.get(sha256=sha)
    assert row is not None and row.source == "fetched"
    assert row.provenance["url"] == "https://x.com/clip.mp4"

async def test_an_automatic_reading_keeps_the_item_it_read(wiring, monkeypatch):
    """`social_fetch` and a summons look through `media_look`; a PERSISTED look keeps the
    item's bytes, so the `code` its answer carries resolves on the follow-up — the signed
    url it came from expires."""
    from nora.agent.toolkit.media import media_look
    await _fake_download(monkeypatch)
    index = FakeMediaObjectStore([])
    tool = wiring["build"](media_store=index)
    look = media_look(tool._tool_func, caller="social_fetch", persist=True,
                      max_video_seconds=60)
    out = await look.fetch(url="https://x.com/pic.png")
    assert out["status"] == "ok"
    assert out["code"] == PNG_SHA[:6]
    row = await index.get(sha256=PNG_SHA)
    assert row is not None and row.source == "fetched"

    transient = media_look(tool._tool_func, caller="social_fetch",
                           persist=False, max_video_seconds=60)
    out = await transient.fetch(url="https://x.com/story.png")
    assert out["status"] == "ok"
    assert out["code"] is None, "a story frame stays transient"

async def test_a_url_cache_hit_makes_no_vision_call(wiring, monkeypatch):
    """The description cache is keyed by content hash, and the URL path uses
    the SAME key as the code path — a URL view of bytes the conversation
    already described is a cache hit, not a second model call."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    first = await _call(wiring["build"](), code=PNG_SHA[:6])
    assert first["status"] == "ok"

    async def fake_download(url: str) -> tuple[bytes, str]:
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)
    second = await _call(wiring["build"](), url="https://x.com/same.jpg")
    assert second["status"] == "ok"
    assert second["description"] == first["description"]
    assert wiring["vision"].calls == 1  # the code-path describe, not a second

async def test_a_failed_download_is_unavailable_not_a_guess(wiring, monkeypatch):
    async def fake_download(url: str) -> tuple[bytes, str]:
        return b"", ""
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)
    out = await _call(wiring["build"](), url="https://x.com/dead.jpg")
    assert out["status"] == "unavailable"
    assert wiring["vision"].calls == 0

async def test_a_url_with_an_identifier_is_refused_before_any_download(wiring, monkeypatch):
    calls = []

    async def fake_download(url: str) -> tuple[bytes, str]:
        calls.append(url)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)
    out = await _call(wiring["build"](), url="https://x.com/p.jpg?u=%2B85212345678")
    assert out["status"] == "nothing_found"
    assert calls == []  # the egress screen ran first

async def test_a_non_http_url_is_refused(wiring, monkeypatch):
    calls = []

    async def fake_download(url: str) -> tuple[bytes, str]:
        calls.append(url)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)
    out = await _call(wiring["build"](), url="file:///etc/passwd")
    assert out["status"] == "nothing_found"
    assert calls == []

@pytest.mark.parametrize("url", _INSTAGRAM_PAGES)
async def test_an_instagram_page_link_is_sent_to_instagram_read_without_a_download(
    wiring, monkeypatch, url,
):
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert out == {"status": "nothing_found", "note": _INSTAGRAM_PAGE_LINK}
    assert calls == [], "an Instagram page was downloaded"
    assert wiring["vision"].calls == 0
    assert "social_fetch" in out["note"]
    assert not re.search("[\u2013\u2014]", out["note"]), "ADR 0015: no dash in a note"

async def test_an_instagram_page_link_is_routed_even_with_media_unconfigured(wiring):
    """The answer is a route, not a reading, so it does not wait on custody
    or a vision client: «I can't look at media» would send her nowhere."""
    out = await _call(
        wiring["build"](blob_store=None), url="https://www.instagram.com/reel/SynthReel01/",
    )
    assert out == {"status": "nothing_found", "note": _INSTAGRAM_PAGE_LINK}

@pytest.mark.parametrize("url", [
    # Pasted without a scheme, the way `social_fetch` accepts a link.
    "instagram.com/reel/SynthReel01/",
    "www.instagram.com/p/SynthPost_2/",
])
async def test_a_page_link_without_a_scheme_gets_the_page_link_note(wiring, monkeypatch, url):
    """A scheme-less link is routed like any other: «that doesn't look like a
    link I can open» would send her nowhere. Read the way `social_fetch`
    reads a pasted link."""
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert out == {"status": "nothing_found", "note": _INSTAGRAM_PAGE_LINK}
    assert calls == []

@pytest.mark.parametrize("url", [
    "https://m.instagram.com/reel/SynthReel01/",
    "https://m.instagram.com/p/SynthPost_2/?igsh=c3ludGhldGlj",
    "m.instagram.com/stories/some.account/3000000000000000001",
    "https://m.instagram.com/some.account/",
])
async def test_a_mobile_page_link_is_refused_and_asks_for_the_www_link(wiring, monkeypatch, url):
    """`m.instagram.com` is not a host `parse_link` accepts, and it stays that way.
    A page path on it is still a page, not media: nothing is downloaded, and the note asks
    for the www link, since `social_fetch` would refuse this one too."""
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert out == {"status": "nothing_found", "note": _INSTAGRAM_MOBILE_PAGE_LINK}
    assert calls == []
    assert "www.instagram.com" in out["note"]
    assert not re.search("[\u2013\u2014]", out["note"]), "ADR 0015: no dash in a note"

@pytest.mark.parametrize("url", [
    # An item's own file, the shape `social_fetch` returns: a CDN host.
    "https://scontent.cdninstagram.com/v/t51.2885-15/synthetic.jpg",
    "https://x.com/pic.jpg",
    # An Instagram host that is not a page: nothing `parse_link` or the
    # mobile check reads.
    "https://www.instagram.com/explore/",
])
async def test_a_url_that_is_not_an_instagram_page_still_downloads(wiring, monkeypatch, url):
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert calls == [url]
    assert out["status"] == "ok"
    assert out["description"] == "A red one-pixel square."

@pytest.mark.parametrize("url", [
    "https://x.com/synth_user01/status/9000000000000000001",
    "https://twitter.com/synth_user02",
    "https://mobile.x.com/synth_user03/status/9000000000000000003",
    "https://mobile.twitter.com/synth_user04",
    "x.com/synth_user01/status/9000000000000000001",  # no scheme
    "https://x.com/i/web/status/9000000000000000006",  # id-only post link
    "https://x.com/synth_user01/status/9000000000000000001/photo/1",  # trailing segment ignored
    "https://x.com/synth_user01/status/9000000000000000001?s=20",  # share junk in the query
    "https://X.COM/synth_user06",  # urlsplit().hostname lowercases the host
])
async def test_an_x_link_is_sent_to_x_read_without_a_download(wiring, monkeypatch, url):
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert out["status"] == "nothing_found"
    assert "social_fetch" in out["note"]
    assert calls == [], "an X link was downloaded"
    assert wiring["vision"].calls == 0
    assert not re.search("[–—]", out["note"]), "ADR 0015: no dash in a note"

@pytest.mark.parametrize("url", [
    "https://t.co/synthShort1",  # a shortener, not X's own page
    "https://pbs.twimg.com/media/synthetic.jpg",  # X's own CDN file
    "https://x.com.evil.example/synth_user01",  # a lookalike host
    "https://x.com/explore",  # a reserved X page, not an account
])
async def test_an_x_shaped_url_that_is_not_a_page_still_downloads(wiring, monkeypatch, url):
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert calls == [url]
    assert out["status"] == "ok"
    assert out["description"] == "A red one-pixel square."

@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/in/synth-person-01",
    "https://linkedin.com/company/synth-company-01",
    "https://hk.linkedin.com/in/synth-person-02",
    "linkedin.com/in/synth-person-01",  # no scheme
])
async def test_a_linkedin_person_or_company_link_is_sent_to_linkedin_read(wiring, monkeypatch, url):
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert out["status"] == "nothing_found"
    assert "social_fetch" in out["note"]
    assert calls == [], "a LinkedIn link was downloaded"
    assert wiring["vision"].calls == 0
    assert not re.search("[–—]", out["note"]), "ADR 0015: no dash in a note"

@pytest.mark.parametrize("url", [
    "https://m.linkedin.com/in/synth-person-03",
    "https://m.linkedin.com/company/synth-company-04?igsh=c3ludGhldGlj",
    "m.linkedin.com/in/synth-person-03",
])
async def test_a_mobile_linkedin_link_is_refused_and_asks_for_the_www_link(
    wiring, monkeypatch, url,
):
    """`m.linkedin.com` is not a host `parse_link` accepts (the country subdomain charset is
    exactly two letters, and `m` is one)."""
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert out["status"] == "nothing_found"
    assert calls == []
    assert "www.linkedin.com" in out["note"]
    assert not re.search("[–—]", out["note"]), "ADR 0015: no dash in a note"

@pytest.mark.parametrize("url", [
    # A LinkedIn post: recognised by the parser, never claimed — social_fetch
    # cannot read one from its link, and media_fetch may still find media on
    # the page.
    "https://www.linkedin.com/posts/synth-person-01_synthetic-activity-9000000000000000001/",
    "https://lnkd.in/synthShort2",  # a shortener, not LinkedIn's own page
    "https://media.licdn.com/dms/image/synthetic.jpg",  # LinkedIn's own CDN file
])
async def test_a_url_that_is_not_a_linkedin_page_still_downloads(wiring, monkeypatch, url):
    calls: list[str] = []

    async def fake_download(got: str) -> tuple[bytes, str]:
        calls.append(got)
        return RED_PNG, "image/jpeg"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)

    out = await _call(wiring["build"](), url=url)

    assert calls == [url]
    assert out["status"] == "ok"
    assert out["description"] == "A red one-pixel square."

async def test_code_and_url_together_or_neither_is_nothing_found(wiring):
    out = await _call(wiring["build"](), code=PNG_SHA[:6], url="https://x.com/p.jpg")
    assert out["status"] == "nothing_found"
    assert wiring["vision"].calls == 0
    out2 = await _call(wiring["build"]())
    assert out2["status"] == "nothing_found"
    assert wiring["vision"].calls == 0

async def test_a_code_beside_an_instagram_page_url_is_never_redirected(wiring):
    """`NativeTool.link_inputs`'s `unless="code"` must hold: a `code` given
    alongside an Instagram page `url` is judged by `media_fetch`'s OWN "exactly
    one target" refusal, never by the link-owner registry's redirect.
    Reverting `unless="code"` sends this to the Instagram redirect note
    instead; no other test pairs a real `code` with an Instagram page `url`."""
    out = await _call(
        wiring["build"](), code=PNG_SHA[:6], url="https://www.instagram.com/p/SynthPost01/",
    )
    assert out["status"] == "nothing_found"
    assert "social_fetch" not in out["note"], out["note"]
    assert out["note"] == (
        "Give me either the short media code from this "
        "conversation or the link to a picture or a video."
    )
    assert wiring["vision"].calls == 0

async def test_a_url_describes_a_video_with_the_video_model(wiring, monkeypatch):
    """The URL path resolves the media type from the response and routes to
    the per-modality describer exactly like a stored blob — a linked video
    uses [media.describe.video]'s model, never the image default."""
    async def fake_download(url: str) -> tuple[bytes, str]:
        return b"\x00\x00\x00\x18ftypmp42", "video/mp4"
    monkeypatch.setattr("nora.media.adapters.tools.fetch._download_media", fake_download)
    tool = wiring["build"](
        describe_models={"image": "test/image-model", "video": "test/video-model"},
    )
    out = await _call(tool, url="https://x.com/clip.mp4")
    assert out["status"] == "ok"
    # CountingVision records no model; a video WITHOUT a named describer is
    # `unavailable`, which the video-model wiring above must have avoided.
    assert wiring["vision"].calls == 1
    # And the same URL with video unconfigured is honestly `unavailable`.
    out2 = await _call(wiring["build"](), url="https://x.com/clip.mp4")
    assert out2["status"] == "unavailable"

async def test_the_bracketed_marker_resolves_too(wiring):
    """The model is shown `[image a3f2c1]` and may quote the whole marker back."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    out = await _call(wiring["build"](), code=f"[image {PNG_SHA[:6]}]")
    assert out["status"] == "ok"

async def test_a_second_fetch_of_the_same_hash_makes_no_mimo_call(wiring):
    """The cache is keyed by sha256, checked before any MiMo call. Reverting the
    cache lookup in `media_fetch` turns this red: the count becomes 2."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    tool = wiring["build"]()
    first = await _call(tool, code=PNG_SHA[:6])
    second = await _call(tool, code=PNG_SHA[:6])
    assert first["description"] == second["description"] == "A red one-pixel square."
    assert wiring["vision"].calls == 1, "the second fetch called MiMo again"
    assert wiring["metrics"].get("nora_media_fetch_total", status="ok", cached="true") == 1
    assert wiring["metrics"].get("nora_media_fetch_total", status="ok", cached="false") == 1

async def test_the_cache_survives_across_tags_not_just_within_one(wiring):
    """The cache lives on the registry (per process), so a fresh tool built for a
    later tag still hits it — a per-tag cache would never hit."""
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)
    await _call(wiring["build"](), code=PNG_SHA[:6])       # tag 1
    await _call(wiring["build"](), code=PNG_SHA[:6])       # tag 2, new tool, same cache
    assert wiring["vision"].calls == 1

async def test_a_cold_process_still_hits_the_durable_store():
    store = FakeMediaDescriptionStore()
    store.descriptions["a" * 64] = "a cartoon cat"
    cache = VisionCache(store=store)

    assert cache.get("a" * 64) is None, "memory is genuinely cold"
    assert await cache.aget("a" * 64) == "a cartoon cat"
    assert cache.get("a" * 64) == "a cartoon cat", "a durable hit warms memory"

async def test_a_memory_hit_never_touches_the_store():
    store = FakeMediaDescriptionStore()
    cache = VisionCache(store=store)
    cache.put("a" * 64, "a cartoon cat")

    assert await cache.aget("a" * 64) == "a cartoon cat"
    assert store.described == []

async def test_a_store_outage_degrades_to_a_miss_not_an_error():
    cache = VisionCache(store=FakeMediaDescriptionStore(unavailable=True))

    assert await cache.aget("a" * 64) is None
    await cache.aput("a" * 64, "a cartoon cat", model="mimo")
    assert cache.get("a" * 64) == "a cartoon cat", "memory still works"

async def test_aput_writes_only_the_content_level_no_sticker_identity():
    """`media_fetch` has no platform-side sticker identity for an image a
    human pointed at by handle — only content. `aput` must write the CONTENT
    level (`describe`) with an empty platform/token, never invent one."""
    store = FakeMediaDescriptionStore()
    cache = VisionCache(store=store)

    await cache.aput("a" * 64, "a cartoon cat", model="mimo")

    assert store.remembered == [("", "", "a" * 64)]
    assert await store.describe(sha256="a" * 64) == "a cartoon cat"

async def test_a_durable_hit_still_runs_the_identifier_screen_on_serve(wiring):
    """The property `VisionCache`'s docstring argues for: a hit at EITHER tier
    can never bypass `scan_identifiers`, because the screen runs on every
    SERVE, in the tool — never at store time. Simulate a cold process (memory
    empty, durable store already holds a description with a UUID in it) and
    confirm the served result is still screened."""
    uuid = "12345678-1234-1234-1234-1234567890ab"
    descriptions = FakeMediaDescriptionStore()
    descriptions.descriptions[PNG_SHA] = f"A screenshot showing id {uuid}."
    cache = VisionCache(store=descriptions)
    await _append_image(wiring["store"], conversation_id="g1", sha256=PNG_SHA)

    tool = wiring["build"](vision_cache=cache)
    out = await _call(tool, code=PNG_SHA[:6])

    assert out["status"] == "ok"
    assert out.get("withheld") is True
    assert uuid not in repr(out)
    # The durable hit made no MiMo call — it warmed memory instead.
    assert wiring["vision"].calls == 0
