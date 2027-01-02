import pytest

from nora.agent.catalog.groups import (
    NATIVE_TOOL_BUDGETS,
)
from nora.agent.guards import Deliverer
from nora.agent.tool_deps import (
    ConversationDeps,
    MediaDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs, build_tools
from nora.domain.media import MediaObject
from nora.domain.ports import ImageResult, SendResult
from nora.obs.metrics import Metrics
from nora.testing import (
    FakeBlobStore,
    FakeMediaObjectStore,
)
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.tool_helpers import (
    _DASHES,
    TARGET,
    _assert_noted,
    _BrokenMediaStore,
    _call,
    _deliverer,
    _GifSource,
    _held_image_tools,
    _held_tools,
    _ImageGenerator,
    _make_image,
    _NoAttachmentsSink,
    _nod,
    _Picker,
    _RaisingGenerator,
    _RecordingRelay,
    _tools_over,
    _with_image_tools,
    library_memory,
)
from tests.tool_helpers import (
    wiring as wiring,
)
from tests.tool_helpers import (
    wiring_with as wiring_with,
)


def _conv(**kw):
    return ToolCollaborators(conversation=ConversationDeps(**kw))

def _over(wiring, deliverer, *, relay_turn=False, **conv):
    return _tools_over(wiring, deliverer, collaborators=_conv(**conv), relay_turn=relay_turn)

def _build(wiring, deliverer, *, collabs=None, fire_turn=False, question="", runtime=None):
    turn = TurnDeps(store=wiring["store"], conversation_id="g1", conversation_type="group",
                    persons=wiring["persons"], deliverer=deliverer, metrics=wiring["metrics"],
                    room=wiring["room"], fire_turn=fire_turn, question=question)
    c = collabs if collabs is not None else ToolCollaborators(runtime=runtime or RuntimeDeps())
    return {t.tool_name: t for t in build_tools(
        deps=ToolDeps(zone=HONG_KONG, turn=turn, collaborators=c))}

async def test_a_gif_caption_is_stripped_of_media_markers_like_a_reply(wiring):
    """A caption is text the room sees, so a quoted marker is stripped from it
    exactly as `reply_send` strips one: from what is SENT and from what is
    RECORDED as hers."""
    source = _GifSource()
    tools = _build(wiring, wiring["deliverer"], collabs=_conv(giphy_source=source))

    await _call(tools["gif_search"], query="happy dance")
    out = await _call(
        tools["message_send"], media="happy-1",
        caption="睇下呢個 [cover image c0de01] [image a3f2c1]",
    )

    assert out == {"status": "ok"}
    assert wiring["sink"].texts == ["睇下呢個  "]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert "c0de01" not in row.body and "a3f2c1" not in row.body
    assert row.body == "睇下呢個 [GIF: happy dance]"

async def test_gif_send_failure_raises_so_the_agent_can_send_a_text_reply(wiring):
    source = _GifSource(attachment=None)
    source.attachment = None
    tools = {tool.tool_name: tool for tool in build_tools(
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
                                                    ),
                                                    collaborators=ToolCollaborators(conversation=ConversationDeps(giphy_source=source)),
                                                ),
                                            )}

    await _call(tools["gif_search"], query="happy dance")
    with pytest.raises(RuntimeError, match="GIF unavailable"):
        await _call(tools["message_send"], media="happy-1")
    assert await _call(tools["message_send"], text="搵唔到張啱嘅 GIF，不過笑死") == {"status": "ok"}

async def test_a_picked_gif_goes_out_under_her_words_in_one_message(wiring, wiring_with):
    picker, source = _Picker(_nod("with")), _GifSource()
    tools = wiring_with(collaborators=_conv(giphy_source=source, reaction_picker=picker))
    assert await _call(tools["message_send"], text="乖你個頭") == {"status": "ok"}
    assert wiring["sink"].texts == ["乖你個頭"]
    assert wiring["sink"].sent_attachments == [(source.attachment,)]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert row.body == "乖你個頭 [GIF: dog nodding]"

async def test_a_reaction_only_reply_can_be_replaced_by_the_gif(wiring, wiring_with):
    picker, source = _Picker(_nod("alone")), _GifSource()
    tools = wiring_with(collaborators=_conv(giphy_source=source, reaction_picker=picker))
    assert await _call(tools["message_send"], text="好，抖下。") == {"status": "ok"}
    assert wiring["sink"].texts == [""]
    assert wiring["sink"].sent_attachments == [(source.attachment,)]

async def test_a_longer_reply_goes_out_first_and_the_gif_follows_it(wiring, wiring_with):
    long = "10 點開波，12 點左右散，三多見，陀螺盤記得帶埋出嚟"
    picker, source = _Picker(_nod("alone")), _GifSource()
    tools = wiring_with(collaborators=_conv(giphy_source=source, reaction_picker=picker))
    assert await _call(tools["message_send"], text=long) == {"status": "ok"}
    # Never replaced, whatever the picker said: it was judged after it went.
    assert wiring["sink"].texts == [long, ""]
    assert wiring["sink"].sent_attachments == [(), (source.attachment,)]
    row = (await wiring["store"].recent(conversation_id="g1", limit=1))[0]
    assert row.body == "[GIF: dog nodding]"

async def test_a_held_reply_gets_no_gif_after_it(wiring):
    picker = _Picker(_nod("with"))
    store, doctrine = wiring["store"], wiring["doctrine"]
    held = Deliverer(
        store=store, adapter=SinkSender(), target=TARGET, doctrine=doctrine, canary="C",
        tag_id="t-held", nora_sender_id="nora", message_cap=NATIVE_TOOL_BUDGETS["message_send"],
        audience="tag", metrics=Metrics(), send_permitted=False,
    )
    tools = _build(wiring, held, collabs=_conv(giphy_source=_GifSource(), reaction_picker=picker))
    long = "一個幾長嘅答案，講晒成件事點解會咁，同埋下一步點做"
    answer = await _call(tools["message_send"], text=long)
    assert answer["status"] == "held_for_review" and picker.asked == []

async def test_only_the_first_reply_of_a_turn_is_offered_to_the_picker(wiring, wiring_with):
    picker = _Picker(None)
    tools = wiring_with(collaborators=_conv(giphy_source=_GifSource(), reaction_picker=picker))
    await _call(tools["message_send"], text="一")
    await _call(tools["message_send"], text="二")
    assert picker.asked == ["一"]
    assert wiring["sink"].sent_attachments == [(), ()]

async def test_a_gif_the_platform_refuses_still_sends_her_words(wiring):
    sink = _NoAttachmentsSink()
    deliverer = Deliverer(
        store=wiring["store"], adapter=sink, target=TARGET, doctrine=wiring["doctrine"], canary="C",
        tag_id="t-noatt", nora_sender_id="nora", message_cap=NATIVE_TOOL_BUDGETS["message_send"],
        audience="tag", metrics=Metrics(),
    )
    collabs = _conv(giphy_source=_GifSource(), reaction_picker=_Picker(_nod("alone")))
    tools = _build(wiring, deliverer, collabs=collabs)
    assert await _call(tools["message_send"], text="係囉") == {"status": "ok"}
    assert sink.texts == ["係囉"]

@pytest.mark.parametrize("mode", ["with", "alone"])
@pytest.mark.parametrize("raised", [False, True], ids=["uncertain", "raised"])
async def test_her_words_do_not_follow_a_gif_that_may_have_arrived(wiring, raised, mode):
    """They went out as its caption: sent again, the room could read them twice."""
    sends = []

    class _MayHaveArrived(SinkSender):
        async def send(self, target, text, *_args, **_kw):
            sends.append(text)
            if raised:
                raise RuntimeError("lost")
            return SendResult(ok=False, uncertain=True)

    deliverer = Deliverer(
        store=wiring["store"], adapter=_MayHaveArrived(), target=TARGET,
        doctrine=wiring["doctrine"], canary="C", tag_id="t-maybe", nora_sender_id="nora",
        message_cap=NATIVE_TOOL_BUDGETS["message_send"], audience="tag", metrics=Metrics(),
    )
    collabs = ToolCollaborators(
        media=MediaDeps(image_generator=_ImageGenerator()),
        conversation=ConversationDeps(giphy_source=_GifSource(),
                                      reaction_picker=_Picker(_nod(mode))))
    tools = _build(wiring, deliverer, collabs=collabs)
    answer = await _call(tools["message_send"], text="係囉")
    assert sends == ["係囉" if mode == "with" else ""]
    assert deliverer.send_unresolved == 1  # so no recovery says the words either
    assert answer["status"] == "held_for_review" and "may or may not" in answer["note"]
    picture = await _call(tools["image_create"], prompt="a cat")
    assert picture["status"] == "held_for_review" and "may or may not" in picture["note"]

async def test_a_fire_turn_never_asks_the_picker(wiring):
    picker = _Picker(_nod("with"))
    turn = TurnDeps(store=wiring["store"], conversation_id="g1", conversation_type="group",
                    persons=wiring["persons"], deliverer=wiring["deliverer"],
                    metrics=wiring["metrics"], room=wiring["room"], fire_turn=True)
    specs = build_tool_specs(deps=ToolDeps(zone=HONG_KONG, turn=turn, collaborators=_conv(
        giphy_source=_GifSource(), reaction_picker=picker)))
    reply = next(s for s in specs if s.name == "message_send")
    assert await reply.call("聽日食飯") == {"status": "ok"}
    assert picker.asked == [] and wiring["sink"].sent_attachments == [()]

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
    """ custody scope: media_search searches Nora's OWN media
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
    """: a 6-hex prefix collision is a QUESTION, never a default —
    media_send must refuse exactly like media_fetch does,
    never silently pick the first."""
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

async def test_image_create_references_passed_as_custody_handle(wiring):
    gen = _ImageGenerator()
    tools = await _held_image_tools(wiring, gen, "a3f2c1")
    result = await _call(tools["image_create"], prompt="edit this", reference_images=["a3f2c1"])
    assert result["status"] == "ok"
    refs = gen.calls[0].get("reference_images")
    assert refs is not None
    assert refs[0].marker_code == "a3f2c1"

async def test_image_create_references_up_to_the_limit_travel_in_call_order(wiring):
    """The provider receives all references in order ()."""
    gen = _ImageGenerator()
    tools = await _held_image_tools(wiring, gen, "111aaa", "222bbb", "333ccc")
    result = await _call(
        tools["image_create"],
        prompt="combine these", reference_images=["111aaa", "222bbb", "333ccc"],
    )
    assert result["status"] == "ok"
    refs = gen.calls[0].get("reference_images") or ()
    assert [r.marker_code for r in refs] == ["111aaa", "222bbb", "333ccc"]

async def test_image_create_over_the_provider_limit_is_refused_not_truncated(wiring):
    """An over-limit request makes no provider call ()."""
    gen = _ImageGenerator()
    tools = _with_image_tools(wiring, generator=gen, refs_allowed=True)
    result = await _call(
        tools["image_create"],
        prompt="all of us", reference_images=["111aaa", "222bbb", "333ccc", "444ddd"],
    )
    assert result["status"] == "unavailable"
    assert gen.calls == []
    assert "at most 3" in result["note"] and "4 photos" in result["note"]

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
                collaborators=ToolCollaborators(media=MediaDeps(image_generator=_ImageGenerator())),
            ),
            {},
        ),
        "unavailable/not_sent": (
            _tools_over(
                wiring, refusing,
                collaborators=ToolCollaborators(media=MediaDeps(image_generator=_ImageGenerator())),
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
    """Sent-image ok notes only name room photos when references were used."""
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
                    memory=library_memory(), media=MediaDeps(media_store=one, blob_store=full)),
            ),
            "aabbcc",
        ),
        "unavailable/not_sent": (
            _tools_over(
                wiring, refusing,
                collaborators=ToolCollaborators(
                    memory=library_memory(), media=MediaDeps(media_store=one, blob_store=full)),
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

async def test_every_non_ok_gif_status_carries_a_note(wiring):
    """`gif_search` and `media_send`. A failed GIF fetch or send RAISES, so the
    agent falls back to words; that path has no dict and is pinned by
    `test_gif_send_failure_raises_so_the_agent_can_send_a_text_reply`."""
    class _Empty(_GifSource):
        async def search(self, *, query: str):
            return ()

    unwired = _tools_over(wiring, wiring["deliverer"])
    _assert_noted("search/unwired",
                  await _call(unwired["gif_search"], query="slow clap"), "unavailable")
    _assert_noted("search/identifier", await _call(
        _tools_over(
            wiring, wiring["deliverer"],
            collaborators=ToolCollaborators(
                conversation=ConversationDeps(giphy_source=_GifSource()),
            ),
        )["gif_search"],
        query="+85290000101"), "unavailable")
    _assert_noted("search/empty", await _call(
        _tools_over(
            wiring, wiring["deliverer"],
            collaborators=ToolCollaborators(conversation=ConversationDeps(giphy_source=_Empty())),
        )["gif_search"],
        query="slow clap"), "nothing_found")
    _assert_noted("send/unknown_id", await _call(
        _tools_over(
            wiring, wiring["deliverer"],
            collaborators=ToolCollaborators(
                conversation=ConversationDeps(giphy_source=_GifSource()),
            ),
        )["message_send"],
        media="nope"), "unavailable")
    held = _tools_over(
        wiring, _deliverer(wiring, send_permitted=False),
        collaborators=ToolCollaborators(conversation=ConversationDeps(giphy_source=_GifSource())),
    )
    await _call(held["gif_search"], query="happy dance")
    _assert_noted("send/held", await _call(held["message_send"], media="happy-1"),
                  "held_for_review")

async def test_the_gif_candidates_carry_the_untrusted_metadata_note(wiring):
    tools = _tools_over(
        wiring, wiring["deliverer"],
        collaborators=ToolCollaborators(conversation=ConversationDeps(giphy_source=_GifSource())),
    )
    found = await _call(tools["gif_search"], query="happy dance")
    assert found["status"] == "ok"
    assert "untrusted" in found["note"] and "only from these" in found["note"]

async def test_reply_send_tells_a_held_message_apart_from_a_refused_one(wiring):
    tools, held = _held_tools(wiring)

    answer = await _call(tools["message_send"], text="天水圍而家 28 度。")

    assert answer["status"] == "held_for_review", (
        "a held reply that reads as a failure is what makes the model rewrite "
        "it and call again"
    )
    assert held.held_texts == ("天水圍而家 28 度。",)

async def test_reply_send_still_says_refused_when_a_guard_stops_it(wiring):
    """The contrast that keeps the fix honest: a REAL refusal must not read as
    a hold, or the model would stop retrying things it should retry."""
    sink = SinkSender()
    capped = Deliverer(
        store=wiring["store"], adapter=sink, target=TARGET, doctrine=wiring["doctrine"],
        canary="C", tag_id="t-capped", nora_sender_id="nora", message_cap=1,
        audience="tag", metrics=Metrics(),
    )
    tools = _build(wiring, capped, question="who is here",
                   runtime=RuntimeDeps(unit_for=lambda *_a: "ws-main"))

    assert await _call(tools["message_send"], text="first") == {"status": "ok"}
    assert (await _call(tools["message_send"], text="second"))["status"] == "refused"
    assert capped.held_count == 0


def test_a_quote_finds_the_platform_id_under_EITHER_spelling():
    """Quote lookup reads either platform id spelling, preferring id."""
    from nora.conversation.adapters.tools.shared import platform_message_id_of

    assert platform_message_id_of({"id": "1234567890"}) == "1234567890"
    assert platform_message_id_of({"message_id": "mid.$gAASG4nv"}) == "mid.$gAASG4nv"
    # `id` wins when both are present: it is the older spelling and the one
    # three platforms already store, so a row carrying both is not Instagram's.
    assert platform_message_id_of({"id": "a", "message_id": "b"}) == "a"

def test_a_quote_id_is_never_guessed_from_an_unusable_row():
    """Unusable quote values yield None rather than being coerced."""
    from nora.conversation.adapters.tools.shared import platform_message_id_of

    assert platform_message_id_of({}) is None
    assert platform_message_id_of({"id": ""}) is None
    assert platform_message_id_of({"id": True, "message_id": "mid.$real"}) == "mid.$real"
    assert platform_message_id_of("not a dict") is None
    assert platform_message_id_of(None) is None

async def test_room_send_with_no_relay_wired_carries_a_note(wiring):
    """Unwired room_send returns an unavailable note."""
    out = await _call(_tools_over(wiring, wiring["deliverer"])["message_send"],
                      room="signal", text="we're starting")
    _assert_noted("message_send/unwired", out, "unavailable")

def test_reply_send_accepts_a_null_more_instead_of_failing_the_send(wiring):
    """A model that writes `"more": null` must still get its reply sent, and a
    "true" string is the same True the guard reads ()."""
    validate = wiring["tools"]["message_send"]._metadata.validate_input
    assert validate({"text": "hi", "more": None})["more"] is None
    assert validate({"text": "hi", "more": "true"})["more"] is True

async def test_room_send_on_a_relayed_turn_is_refused_and_relays_nothing(wiring):
    """A relayed turn refuses a second destination before contacting the relay."""
    relay = _RecordingRelay()
    tools = _over(wiring, wiring["deliverer"], relay=relay, relay_turn=True)
    out = await _call(tools["message_send"], room="signal", text="pass this on")
    assert out["status"] == "refused"
    assert relay.calls == []

async def test_room_send_on_an_ordinary_turn_still_reaches_the_relay(wiring):
    """The positive control: the same call off a relayed turn is handed to the relay."""
    relay = _RecordingRelay()
    tools = _over(wiring, wiring["deliverer"], relay=relay, relay_turn=False)
    out = await _call(tools["message_send"], room="signal", text="pass this on")
    assert out["status"] == "ok"
    assert len(relay.calls) == 1
    assert relay.calls[0]["room"] == "signal"
    assert "platform" not in relay.calls[0]
    schema = tools["message_send"].tool_spec["inputSchema"]["json"]
    assert schema["properties"]["room"]["type"] == "string"
    assert "enum" not in schema["properties"]["room"]
    assert "platform" not in schema["properties"]

async def test_the_reaction_picker_reads_the_canonical_public_name(wiring, wiring_with):
    from nora.domain.models import DeliveryStatus, TranscriptRow

    own = TranscriptRow(id=100, sender_id="self", sender_name="PreviousLabel", ts=1,
                        body="I checked it", is_nora=True,
                        delivery_status=DeliveryStatus.SENT, raw_json=None)
    picker = _Picker(None)
    tools = wiring_with(
        collaborators=ToolCollaborators(
            conversation=ConversationDeps(giphy_source=_GifSource(), reaction_picker=picker),
            runtime=RuntimeDeps(display_name="AgentAlpha"),
        ),
        transcript=(own,),
    )
    assert await _call(tools["message_send"], text="係囉") == {"status": "ok"}
    assert picker.asked == ["係囉"]
    assert picker.recent == ["AgentAlpha: I checked it"]
