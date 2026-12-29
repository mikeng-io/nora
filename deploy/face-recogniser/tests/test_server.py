from __future__ import annotations

import asyncio
import logging
import threading

import pytest
from aiohttp.test_utils import TestClient, TestServer

import synthetic
from facerec import server
from facerec.engine import png_header

THREE_FACES = synthetic.encode(synthetic.scene(1024, 512, 3))
NO_FACES = synthetic.encode(synthetic.scene(640, 480, 0))


@pytest.fixture
async def make(models):
    made = []

    async def build(concurrency=2, limit=10.0):
        recogniser = server.Recogniser(models, concurrency=concurrency, threads=1,
                                       timeout_seconds=limit)
        client = TestClient(TestServer(server.app(recogniser)))
        await client.start_server()
        made.append((client, recogniser))
        return client, recogniser

    yield build
    for client, recogniser in made:
        await client.close()
        recogniser.close()


async def test_faces_found_answers_ok_with_every_measure_and_the_version(make):
    client, recogniser = await make()
    response = await client.post("/faces", data=THREE_FACES)
    body = await response.json()
    assert response.status == 200 and body["status"] == "ok" and len(body["faces"]) == 3
    assert set(body["faces"][0]) == {"box", "score", "size", "sharpness", "turn", "vector"}
    assert body["version"] == recogniser.version and not body["truncated"]


async def test_no_face_is_nothing_found_not_an_error(make):
    client, _ = await make()
    response = await client.post("/faces", data=NO_FACES)
    body = await response.json()
    assert (response.status, body["status"], body["faces"]) == (200, "nothing_found", [])
    assert body["version"]["fingerprint"].startswith("sha256:")


@pytest.mark.parametrize(("data", "reason"), [
    (b"not a picture", "format"),
    (b"", "empty"),
    (png_header(10_000, 5_001), "too_large"),
])
async def test_an_unreadable_body_is_undecodable(make, data, reason):
    client, _ = await make()
    response = await client.post("/faces", data=data)
    assert response.status == 422
    assert await response.json() == {"status": "undecodable", "reason": reason}


async def test_a_body_over_the_limit_is_refused_unread(make, monkeypatch):
    monkeypatch.setattr(server, "MAX_BODY_BYTES", 1000)
    client, _ = await make()
    response = await client.post("/faces", data=b"\xff\xd8\xff" + b"\0" * 2000)
    assert response.status == 413
    assert await response.json() == {"status": "undecodable", "reason": "too_large"}


async def test_a_failure_fails_that_request_only(make):
    client, recogniser = await make()
    real = recogniser._read
    crashes = iter([True])

    def crash_once(data):
        if next(crashes, False):
            raise MemoryError
        return real(data)

    recogniser._read = crash_once
    failed = await client.post("/faces", data=THREE_FACES)
    assert failed.status == 503
    assert await failed.json() == {"status": "failed", "reason": "error"}
    after = await client.post("/faces", data=THREE_FACES)
    assert after.status == 200 and (await after.json())["status"] == "ok"


async def test_a_slow_image_times_out_and_keeps_its_slot_until_it_ends(make):
    client, recogniser = await make(concurrency=1, limit=0.3)
    release = threading.Event()
    real = recogniser._read

    def stuck(data):
        release.wait(5)
        return real(data)

    recogniser._read = stuck
    first = await client.post("/faces", data=THREE_FACES)
    assert first.status == 503 and (await first.json())["reason"] == "timeout"
    # The stuck work still holds the only slot, so the next request cannot start.
    second = await client.post("/faces", data=THREE_FACES)
    assert second.status == 503 and (await second.json())["reason"] == "busy"
    release.set()
    recogniser._read = real
    for _ in range(50):
        if not recogniser._slots.locked():
            break
        await asyncio.sleep(0.05)
    third = await client.post("/faces", data=THREE_FACES)
    assert third.status == 200


async def test_logs_carry_no_vector_box_or_bytes(make, caplog):
    client, _ = await make()
    caplog.set_level(logging.DEBUG)
    body = await (await client.post("/faces", data=THREE_FACES)).json()
    await client.post("/faces", data=b"not a picture")
    text = caplog.text
    assert "faces ok" in text and "faces undecodable format" in text  # the lines exist
    for face in body["faces"]:
        assert repr(face["vector"][0]) not in text and str(face["vector"][0])[:8] not in text
        assert str(face["box"]) not in text and f"{face['box'][0]}," not in text
    assert "not a picture" not in text


async def test_health_names_the_version(make):
    client, recogniser = await make()
    response = await client.get("/health")
    assert response.status == 200
    assert await response.json() == {"status": "ok", "version": recogniser.version}
