"""Read a transcript attachment through the wake floor at different pass clocks."""

import json
from dataclasses import replace

from nora.domain.media import MediaObject
from nora.domain.media_join import MediaJoin
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.memory import WakeClosed
from nora.obs.metrics import Metrics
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
