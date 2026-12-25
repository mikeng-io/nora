"""An image the bridge tells of by its address, through the real fetcher and the real custody
stage, becomes a label and a handle in the body. The CDN is a loopback server."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import Any

from aiohttp import web

from nora.domain.media import MediaRef
from nora.domain.models import NormalizedMessage
from nora.ingest.stages import media as media_stage
from nora.obs.metrics import Metrics
from nora.platform.instagram.media import InstagramMediaSource
from nora.platform.registry import MediaSourceRegistry
from nora.testing import FakeBlobStore

# Real JPEG magic, so the wildcard type Instagram records is groundable — the
# byte-level reason the comprehension pass can read it at all.
PHOTO = b"\xff\xd8\xff\xe0\x00\x10JFIF pretend jpeg body"
PHOTO_SHA = hashlib.sha256(PHOTO).hexdigest()

ROOM = "1183780976338188"


def _message(url: str = "", text: str = "睇下 [image]", **media: Any) -> NormalizedMessage:
    """What the bridge makes of a message with one file; one without an address has no bytes."""
    ref = MediaRef(platform_id="", media_type="image/*",
                   fetch_token=f"attachment:{url}" if url else "")
    return NormalizedMessage(
        platform="instagram", conversation_id=ROOM, conversation_type="group",
        sender_id="100000000000002", sender_name="example_handle", timestamp=1789985625166,
        body=text, message_id="mid.$generated", raw={}, media=(replace(ref, **media),))


async def _cdn(aiohttp_server, *, body: bytes = PHOTO):
    async def serve(request):
        return web.Response(body=body, content_type="image/jpeg")

    app = web.Application()
    app.router.add_get("/v/t51.2885-15/photo.jpg", serve)
    return await aiohttp_server(app)


async def test_an_instagram_image_ends_up_with_a_label_AND_a_handle(aiohttp_server):
    """End to end: the body is not a bare `睇下 [image]`, a claim that something
    arrived with nothing Nora could resolve."""
    server = await _cdn(aiohttp_server)
    url = server.make_url("/v/t51.2885-15/photo.jpg")
    message = _message(str(url), platform_id="970288316113989")

    metrics = Metrics()
    blobs = FakeBlobStore()
    out = await media_stage.run(
        message=message,
        sources=MediaSourceRegistry([InstagramMediaSource(
            attachment_host_suffixes={url.host},
        )]),
        blobs=blobs, metrics=metrics,
    )

    assert out.body == f"睇下 [image {PHOTO_SHA[:6]}]"
    assert blobs.blobs[PHOTO_SHA] == PHOTO
    assert metrics.get("nora_media_custody_total", platform="instagram",
                       status="stored") == 1


async def test_the_stored_type_is_ground_from_the_bytes_not_left_a_wildcard(
    aiohttp_server,
):
    """The bridge can say only `image/*`, which the comprehension pass cannot
    declare to a model. Custody reads the type from the bytes."""
    server = await _cdn(aiohttp_server)
    url = server.make_url("/v/t51.2885-15/photo.jpg")
    message = _message(str(url))

    out = await media_stage.run(
        message=message,
        sources=MediaSourceRegistry([InstagramMediaSource(
            attachment_host_suffixes={url.host},
        )]),
        blobs=FakeBlobStore(), metrics=Metrics(),
    )

    assert out.media_blobs[0].media_type == "image/jpeg"


async def test_one_time_media_is_recorded_and_never_fetched(aiohttp_server):
    """View-once media must stay unfetched: on Instagram, fetching IS viewing
    and is visible to the sender. The turn still says something arrived — with
    no handle, because Nora does not hold it — and the loss is counted with a
    reason that says «nothing to fetch», not «the CDN failed»."""
    server = await _cdn(aiohttp_server)
    message = _message(text="[file]", media_type="")

    metrics = Metrics()
    out = await media_stage.run(
        message=message,
        sources=MediaSourceRegistry([InstagramMediaSource(
            attachment_host_suffixes={server.host},
        )]),
        blobs=FakeBlobStore(), metrics=metrics,
    )

    assert out.body == "[file]"
    assert out.media_blobs == ()
    assert metrics.get("nora_media_custody_total", platform="instagram",
                       status="not_supported") == 1


async def test_an_image_from_a_host_the_allowlist_refuses_never_gains_a_handle(
    aiohttp_server,
):
    """The url comes off the EVENT, so a forged payload is a fetcher pointed
    anywhere. A refused host must cost the bytes and never the message, and
    must not leave a handle claiming custody Nora does not have."""
    server = await _cdn(aiohttp_server)
    url = server.make_url("/v/t51.2885-15/photo.jpg")
    message = _message(str(url))

    metrics = Metrics()
    out = await media_stage.run(
        message=message,
        # The default allowlist: Instagram's own two domains, which a loopback
        # host is not under.
        sources=MediaSourceRegistry([InstagramMediaSource()]),
        blobs=FakeBlobStore(), metrics=metrics,
    )

    assert out.body == "睇下 [image]"
    assert out.media_blobs == ()
    assert metrics.get("nora_media_custody_total", platform="instagram",
                       status="bad_token") == 1
