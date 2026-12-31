"""Read stored media readings through the wake floor and search at different pass clocks."""

import json
from dataclasses import replace

from nora.domain.media import MediaObject
from nora.domain.media_join import MediaJoin
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.memory import ActAuthority, WakeClosed, act_pass
from nora.obs.metrics import Metrics
from tests.infra.test_act_envelope import PASS
from tests.infra.test_media_items import blob
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import (
    WakeModel,
    _block,
    _stored_message,
    claim,
    observation,
    runner,
)


async def test_wake_transcript_shows_only_the_attachment_reading_held_at_its_ceiling(scenario):
    store = SqlMediaObjectStore(scenario.engine)
    media = blob("earlier-attachment")
    marker = f"[image {media.sha256[:6]}]"
    await _stored_message(scenario, "photo", marker, media_json=json.dumps([{
        "sha256": media.sha256, "media_type": media.media_type, "size": media.size,
    }]))
    assert await store.save(obj=MediaObject(
        media.sha256, media.media_type, media.size, "inbound", "", created_at_ms=1,
    ))
    before = await scenario.now()
    assert await store.comprehend(sha256=media.sha256, title="First reading", description="",
                                  content="", model="fixture")
    between = await scenario.now()
    assert await store.comprehend(sha256=media.sha256, title="Later reading", description="",
                                  content="", model="fixture")
    join = MediaJoin(store=store, screen=lambda _: None, metrics=Metrics())

    async def transcript(at, *, replaying=True):
        model = WakeModel([])
        batch = replace(claim(observation("photo")), claimed=at)
        wake = runner(scenario, model, replaying=replaying, media_join=join)
        assert isinstance(await wake.run(batch), WakeClosed)
        return _block(model.prompt(), "transcript")

    bare = await transcript(before)
    assert marker in bare and "reading" not in bare
    earlier = await transcript(between)
    assert "First reading" in earlier and "Later reading" not in earlier
    assert "Later reading" in await transcript(between, replaying=False)


async def _generated(store, name, title, at_ms):
    media = blob(name)
    assert await store.save(obj=MediaObject(
        media.sha256, media.media_type, media.size, "generated", "", created_at_ms=at_ms,
        provenance={"platform": "signal", "conversation_id": "g1"}))
    assert await store.comprehend(sha256=media.sha256, title=title, description="",
                                  content="", model="fixture")
    return media.sha256


async def _search(store, query, ceiling):
    context = replace(PASS, ceiling=ceiling)
    with act_pass(ActAuthority(PASS.unit, "fixture-person", room=PASS.room,
                               pass_context=context)):
        found = await store.lookup_search(
            query=query, rooms=("signal:g1",), limit=40, sources=("generated",))
    assert found.available
    return [obj.title for obj in found.objects.values()]


async def test_a_replayed_search_matches_the_reading_held_at_its_ceiling(scenario):
    store = SqlMediaObjectStore(scenario.engine)
    sha = await _generated(store, "card", "First card", 1)
    between = await scenario.now()
    assert await store.comprehend(sha256=sha, title="Later poster", description="",
                                  content="", model="fixture")

    assert await _search(store, "poster", between) == []
    assert await _search(store, "card", between) == ["First card"]
    assert await _search(store, "poster", None) == ["Later poster"]


async def test_media_made_after_the_ceiling_never_fills_a_replayed_search(scenario):
    store = SqlMediaObjectStore(scenario.engine)
    await _generated(store, "kept", "a birthday card", 1)
    at = await scenario.now()
    for n in range(40):
        await _generated(store, f"later-{n}", f"a later card {n}", 2 + n)

    assert await _search(store, "card", at) == ["a birthday card"]
    assert "a birthday card" not in await _search(store, "card", None)
