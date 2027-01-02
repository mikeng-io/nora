from nora.agent.tool_deps import (
    MediaDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.models import NormalizedMessage
from nora.domain.ports import ImageResult
from nora.testing import (
    FakeBlobStore,
    FakeMediaObjectStore,
)
from tests.builders import HONG_KONG
from tests.tool_helpers import (
    _DASHES,
    TARGET,
    _assert_noted,
    _call,
    _deliverer,
    _NoAttachmentsSink,
    _tools_over,
    library_memory,
    library_room,
)
from tests.tool_helpers import (
    wiring as wiring,
)
from tests.tool_helpers import (
    wiring_with as wiring_with,
)

# ---- image_create -------------------------


class _ImageGenerator:
    """A fake `ImageGenerator` the tool tests inject — no provider, no
    network. The behavioural contract over the REAL adapter lives in
    `tests/contract/test_image_generator_contract.py`; these tests pin the
    tool's own layer: the docstring gate, the wiring-gap state, the
    reference privacy gate, the direct-send path."""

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


async def test_image_create_wiring_gap_is_unavailable(wiring):
    """`[image_gen] enabled = false` — the shipped state. The tool exists,
    and answers `unavailable` with a plain note that does NOT tell the model
    there is no such image (that would be a fabricated negative)."""
    tools = _with_image_tools(wiring, generator=None)
    result = await _call(tools["image_create"], prompt="a cat")
    assert result["status"] == "unavailable"
    # The note states the CAPABILITY gap plainly — and instructs the model
    # not to claim the image doesn't exist (a fabricated negative).
    assert "can't make images" in result["note"].lower()


async def test_image_create_ok_returns_the_artifact(wiring):
    gen = _ImageGenerator()
    tools = _with_image_tools(wiring, generator=gen)
    result = await _call(tools["image_create"], prompt="a cat")
    assert result["status"] == "ok"
    # Raw bytes → direct-send path: delivered as an attachment, no URL.
    assert result["sent"] is True
    assert gen.calls[0]["prompt"] == "a cat"
    assert wiring["deliverer"].delivered is True


async def test_image_create_reference_respects_the_privacy_gate(wiring):
    """`allow_reference_images = false` (the shipped default): a reference
    request is `unavailable` with a capability note — NOT a lookup miss and
    NOT a network call."""
    gen = _ImageGenerator()
    tools = _with_image_tools(wiring, generator=gen, refs_allowed=False)
    result = await _call(tools["image_create"], prompt="edit this", reference_images=["a3f2c1"])
    assert result["status"] == "unavailable"
    assert gen.calls == []  # the gate refused before the provider was touched


# ---- media_search / media_send ( — unified media library) ---------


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


async def test_media_search_wiring_gap_is_unavailable(wiring):
    tools = _with_image_tools(wiring, generator=_ImageGenerator(), media_store=None)
    result = await _call(tools["media_search"], query="cat")
    assert result["status"] == "unavailable"


async def test_media_search_returns_metadata(wiring):
    store = FakeMediaObjectStore([_make_image()])
    tools = _with_image_tools(wiring, generator=_ImageGenerator(), media_store=store)
    result = await _call(tools["media_search"], query="cat")
    assert result["status"] == "ok"
    assert result["results"][0]["handle"] == "aabbcc"
    assert result["results"][0]["prompt"] == "a cat"


async def test_media_search_never_returns_inbound(wiring):
    """Custody scope: media_search searches Nora's OWN media
    (generated/fetched), never inbound rows — other people's photos are not
    her library."""
    store = FakeMediaObjectStore([
        _make_image(sha256="aabbccddeeff00112233445566778899" * 2, prompt="a cat",
                    source="generated"),
        _make_image(sha256="112233445566778899aabbccddeeff00" * 2, prompt="a cat",
                    source="inbound"),
    ])
    tools = _with_image_tools(wiring, generator=_ImageGenerator(), media_store=store)
    result = await _call(tools["media_search"], query="cat")
    assert result["status"] == "ok"
    assert len(result["results"]) == 1
    assert result["results"][0]["handle"] == "aabbcc"


async def test_media_send_sends_stored_bytes(wiring):
    store = FakeMediaObjectStore([_make_image()])
    blobs = FakeBlobStore()
    blobs.blobs[_make_image().sha256] = b"PNGDATA"
    tools = _with_image_tools(wiring, generator=_ImageGenerator(),
                              media_store=store, blob_store=blobs)
    result = await _call(tools["message_send"], media="aabbcc", caption="Here is the image")
    assert result["status"] == "ok"
    assert wiring["sink"].sent == [(TARGET, "Here is the image")]
    assert wiring["sink"].sent_attachments[0][0].content == b"PNGDATA"


async def test_media_send_resends_a_kept_clip_as_a_video_file(wiring):
    """A generated clip (kept by the compute poller) goes back out named `.mp4`: as `.png`
    Discord shows the bytes as a broken picture."""
    clip = MediaObject(
        sha256="aabbccddeeff00112233445566778899" * 2, media_type="video/mp4", size=12,
        source="generated", description="a mascot waves",
        provenance={"prompt": "a mascot waves", "platform": "signal", "conversation_id": "g1"},
        created_at_ms=1_700_000_000_000,
    )
    blobs = FakeBlobStore()
    blobs.blobs[clip.sha256] = b"\x00\x00\x00\x18ftypisom"
    tools = _with_image_tools(wiring, generator=_ImageGenerator(),
                              media_store=FakeMediaObjectStore([clip]), blob_store=blobs)
    result = await _call(tools["message_send"], media="aabbcc")
    assert result["status"] == "ok"
    ((attachment,),) = [a for a in wiring["sink"].sent_attachments if a]
    assert attachment.media_type == "video/mp4"
    assert attachment.filename == "nora-media-aabbcc.mp4"


async def test_media_send_unknown_handle_is_nothing_found(wiring):
    store = FakeMediaObjectStore([])
    blobs = FakeBlobStore()
    tools = _with_image_tools(wiring, generator=_ImageGenerator(),
                              media_store=store, blob_store=blobs)
    result = await _call(tools["message_send"], media="ffffff")
    assert result["status"] == "nothing_found"
    assert wiring["deliverer"].delivered is False


async def test_media_send_collision_is_ambiguous(wiring):
    """An ambiguous prefix cannot select an attachment."""
    store = FakeMediaObjectStore([
        _make_image(sha256="aabbcc14575433319544445555667788" * 2, prompt="cat one"),
        _make_image(sha256="aabbcc99998888777766665555444433" * 2, prompt="cat two"),
    ])
    blobs = FakeBlobStore()
    tools = _with_image_tools(wiring, generator=_ImageGenerator(),
                              media_store=store, blob_store=blobs)
    result = await _call(tools["message_send"], media="aabbcc")
    assert result["status"] == "ambiguous"
    assert "could_be" in result
    assert wiring["deliverer"].delivered is False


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


async def test_image_create_references_passed_as_custody_handle(wiring):
    gen = _ImageGenerator()
    tools = await _held_image_tools(wiring, gen, "a3f2c1")
    result = await _call(tools["image_create"], prompt="edit this", reference_images=["a3f2c1"])
    assert result["status"] == "ok"
    refs = gen.calls[0].get("reference_images")
    assert refs is not None
    assert refs[0].marker_code == "a3f2c1"


async def test_image_create_references_up_to_the_limit_travel_in_call_order(wiring):
    """The provider receives all references in order."""
    gen = _ImageGenerator()
    tools = await _held_image_tools(wiring, gen, "111aaa", "222bbb", "333ccc")
    result = await _call(
        tools["image_create"],
        prompt="combine these", reference_images=["111aaa", "222bbb", "333ccc"],
    )
    assert result["status"] == "ok"
    refs = gen.calls[0].get("reference_images") or ()
    assert [r.marker_code for r in refs] == ["111aaa", "222bbb", "333ccc"]


async def test_image_create_counts_a_repeated_code_once(wiring):
    gen = _ImageGenerator()
    tools = await _held_image_tools(wiring, gen, "111aaa", "222bbb", "333ccc")
    result = await _call(
        tools["image_create"], prompt="us",
        reference_images=["111aaa", "[image 111aaa]", "222bbb", "333ccc"],
    )
    assert result["status"] == "ok"
    assert [r.marker_code for r in gen.calls[0]["reference_images"]] == [
        "111aaa", "222bbb", "333ccc"]


async def test_image_create_an_empty_code_is_not_a_text_only_picture(wiring):
    gen = _ImageGenerator()
    tools = _with_image_tools(wiring, generator=gen, refs_allowed=True)
    result = await _call(tools["image_create"], prompt="edit", reference_images=[""])
    assert result["status"] == "nothing_found"
    assert gen.calls == []


async def test_image_create_limit_follows_the_wired_provider(wiring):
    gen = _ImageGenerator()
    gen.max_reference_images = 5
    tools = await _held_image_tools(wiring, gen, "111aaa", "222bbb", "333ccc", "444ddd")
    result = await _call(
        tools["image_create"],
        prompt="all of us", reference_images=["111aaa", "222bbb", "333ccc", "444ddd"],
    )
    assert result["status"] == "ok"
    assert len(gen.calls[0]["reference_images"]) == 4


def test_image_create_description_states_the_live_limit(wiring):
    """The tool schema states the configured reference limit."""
    five, sixteen = _ImageGenerator(), _ImageGenerator()
    five.max_reference_images, sixteen.max_reference_images = 5, 16
    for gen, said in ((five, "at most 5 in one call"), (sixteen, "at most 16 in one call")):
        doc = _with_image_tools(wiring, generator=gen)["image_create"].tool_spec["description"]
        assert said in doc, doc
        assert "{reference_limit}" not in doc
        # No `Args:` line leaked into the description: a parameter named
        # `references` did, because Strands reads `references:` as a header.
        assert "Optional marker codes" not in doc, doc
        # The rendered text, not the source docstring, is what the Level 3
        # ceiling ( §3, 320 cl100k tokens) is about.
        import tiktoken

        assert len(tiktoken.get_encoding("cl100k_base").encode(doc)) <= 320
    unwired = _with_image_tools(wiring, generator=None)["image_create"].tool_spec["description"]
    assert "at most" not in unwired and "{reference_limit}" not in unwired


async def test_image_create_bad_second_reference_is_nothing_found(wiring):
    """A short/garbled marker in ANY slot fails the whole call as
    `nothing_found` — never a partial edit with half the references."""
    gen = _ImageGenerator()
    tools = _with_image_tools(wiring, generator=gen, refs_allowed=True)
    result = await _call(
        tools["image_create"], prompt="edit", reference_images=["a3f2c1", "??"],
    )
    assert result["status"] == "nothing_found"
    assert gen.calls == []


async def test_image_create_quota_maps_to_a_plain_note(wiring):
    gen = _ImageGenerator(result=ImageResult(status="unavailable", reason="quota", provider="xai"))
    tools = _with_image_tools(wiring, generator=gen)
    result = await _call(tools["image_create"], prompt="a cat")
    assert result["status"] == "unavailable"
    assert "quota" in result["note"].lower()


async def test_image_create_auth_maps_to_a_plain_note(wiring):
    gen = _ImageGenerator(result=ImageResult(status="unavailable", reason="auth", provider="xai"))
    tools = _with_image_tools(wiring, generator=gen)
    result = await _call(tools["image_create"], prompt="a cat")
    assert result["status"] == "unavailable"
    assert "re-authorise" in result["note"].lower()


class _RaisingGenerator:
    max_reference_images = 3

    async def generate(self, **kwargs) -> ImageResult:
        raise RuntimeError("provider on fire")


async def test_every_non_ok_image_create_status_carries_a_note(wiring):
    """Every non-ok path of `image_create`, so a path that loses its note
    (the reporting rule for that status) goes red."""
    held = _deliverer(wiring, send_permitted=False)
    refusing = _deliverer(wiring, adapter=_NoAttachmentsSink())
    cases = {
        "unavailable/unwired": (_with_image_tools(wiring, generator=None), {}),
        "unavailable/refs_off": (
            _with_image_tools(wiring, generator=_ImageGenerator()),
            {"reference_images": ["a3f2c1"]},
        ),
        "unavailable/too_many_references": (
            _with_image_tools(wiring, generator=_ImageGenerator(), refs_allowed=True),
            {"reference_images": ["111aaa", "222bbb", "333ccc", "444ddd"]},
        ),
        "nothing_found/link": (
            _with_image_tools(wiring, generator=_ImageGenerator(), refs_allowed=True),
            {"reference_images": ["https://example.com/a3f2c1.png"]},
        ),
        "nothing_found/marker": (
            _with_image_tools(wiring, generator=_ImageGenerator(), refs_allowed=True),
            {"reference_images": ["??"]},
        ),
        "unavailable/raised": (_with_image_tools(wiring, generator=_RaisingGenerator()), {}),
        "nothing_found/refused": (_with_image_tools(wiring, generator=_ImageGenerator(
            result=ImageResult(status="nothing_found", provider="xai"))), {}),
        "unavailable/unhosted": (_with_image_tools(wiring, generator=_ImageGenerator(
            result=ImageResult(status="ok", artifact="data:image/png;base64,AA==",
                               provider="xai"))), {}),
        "held_for_review": (
            _tools_over(
                wiring, held,
                collaborators=ToolCollaborators(
                    media=MediaDeps(image_generator=_ImageGenerator()),
                ),
            ),
            {},
        ),
        "unavailable/not_sent": (
            _tools_over(
                wiring, refusing,
                collaborators=ToolCollaborators(
                    media=MediaDeps(image_generator=_ImageGenerator()),
                ),
            ),
            {},
        ),
    }
    for reason in ("quota", "auth", "rate_limited", "down", "other"):
        cases[f"unavailable/{reason}"] = (_with_image_tools(wiring, generator=_ImageGenerator(
            result=ImageResult(status="unavailable", reason=reason, provider="xai"))), {})
    for case, (tools, kwargs) in cases.items():
        out = await _call(tools["image_create"], prompt="a cat", **kwargs)
        _assert_noted(case, out, case.split("/")[0])


async def test_a_sent_image_note_names_the_photos_only_when_they_were_used(wiring):
    """The `ok` rules that left the description (no handle, no earlier link)
    arrive with the sent image, and a hosted-url `ok` says the link is the
    picture. The «made from photos sent here» clause is pinned by
    tests/unit/test_canonical_self_reference.py, which resolves a real room
    photo."""
    plain = await _call(_with_image_tools(wiring, generator=_ImageGenerator())
                        ["image_create"], prompt="a cat")
    assert plain["status"] == "ok" and plain["sent"] is True
    assert "never quote it" in plain["note"] and "earlier message" in plain["note"]
    assert "photos sent here" not in plain["note"]
    assert not any(d in plain["note"] for d in _DASHES)

    hosted = await _call(_with_image_tools(wiring, generator=_ImageGenerator(
        result=ImageResult(status="ok", artifact="https://drop.example/i.png",
                           provider="xai"))
    )["image_create"], prompt="a cat")
    assert hosted["status"] == "ok" and hosted["url"] == "https://drop.example/i.png"
    assert "this link is the picture" in hosted["note"]


class _BrokenMediaStore(FakeMediaObjectStore):
    async def lookup_search(self, **kwargs):
        raise RuntimeError("index down")

    async def lookup(self, **kwargs):
        raise RuntimeError("index down")

    async def lookup_prefix(self, **kwargs):
        raise RuntimeError("index down")


async def test_every_non_ok_media_library_status_carries_a_note(wiring):
    """`media_search` and `media_send`: every non-ok path returns a note."""
    one = FakeMediaObjectStore([_make_image()])
    two = FakeMediaObjectStore([
        _make_image(sha256="aabbcc14575433319544445555667788" * 2, prompt="cat one"),
        _make_image(sha256="aabbcc99998888777766665555444433" * 2, prompt="cat two"),
    ])
    full = FakeBlobStore()
    full.blobs[_make_image().sha256] = b"PNGDATA"
    held = _deliverer(wiring, send_permitted=False)
    refusing = _deliverer(wiring, adapter=_NoAttachmentsSink())
    search_cases = {
        "unavailable/unwired": _with_image_tools(wiring, media_store=None),
        "unavailable/raised": _with_image_tools(wiring, media_store=_BrokenMediaStore([])),
    }
    for case, tools in search_cases.items():
        _assert_noted(case, await _call(tools["media_search"], query="cat"), case.split("/")[0])
    send_cases = {
        "unavailable/unwired": (_with_image_tools(wiring, media_store=one), "aabbcc"),
        "nothing_found/not_a_handle": (
            _with_image_tools(wiring, media_store=one, blob_store=full), "zz"),
        "nothing_found/absent": (
            _with_image_tools(wiring, media_store=one, blob_store=full), "ffffff"),
        "ambiguous": (_with_image_tools(wiring, media_store=two, blob_store=full), "aabbcc"),
        "unavailable/raised": (_with_image_tools(
            wiring, media_store=_BrokenMediaStore([]), blob_store=full), "aabbcc"),
        "unavailable/no_bytes": (
            _with_image_tools(wiring, media_store=one, blob_store=FakeBlobStore()), "aabbcc"),
        "held_for_review": (
            _tools_over(
                wiring, held,
                collaborators=ToolCollaborators(
                    media=MediaDeps(media_store=one, blob_store=full),
                    memory=library_memory(),
                ),
            ),
            "aabbcc",
        ),
        "unavailable/not_sent": (
            _tools_over(
                wiring, refusing,
                collaborators=ToolCollaborators(
                    media=MediaDeps(media_store=one, blob_store=full),
                    memory=library_memory(),
                ),
            ),
            "aabbcc",
        ),
    }
    for case, (tools, handle) in send_cases.items():
        _assert_noted(case, await _call(tools["message_send"], media=handle), case.split("/")[0])


async def test_a_media_search_note_follows_whether_anything_matched(wiring):
    """«Never claim an image the search did not return» rides with the `ok`,
    and an empty list says plainly that nothing matched."""
    found = await _call(_with_image_tools(
        wiring, media_store=FakeMediaObjectStore([_make_image()]))["media_search"],
        query="cat")
    assert found["results"] and "each result" in found["note"]
    empty = await _call(_with_image_tools(
        wiring, media_store=FakeMediaObjectStore([]))["media_search"], query="cat")
    assert empty["results"] == [] and "Nothing in the library matched" in empty["note"]
