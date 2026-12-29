"""The `FaceFinder` contract: `HttpFaceFinder` against a host that answers with responses
recorded from the real face recogniser container (tests/fixtures/face_recogniser/, drawn
faces), and `FakeFaceFinder`. The `finder` fixture holds both to the port's three answers; the
`adapter` tests pin how the client maps each failure the service or the network can give."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.faces import FaceFinder, FaceResult, FoundFace
from nora.media.adapters.face_finder import HttpFaceFinder
from nora.testing import FakeFaceFinder

RECORDED = Path(__file__).resolve().parents[1] / "fixtures" / "face_recogniser"
OK = json.loads((RECORDED / "ok.json").read_text())
NOTHING = json.loads((RECORDED / "nothing_found.json").read_text())
WITH_FACES = b"\xff\xd8\xff drawn faces"
WITHOUT_FACES = b"\xff\xd8\xff an empty room"
NOT_A_PICTURE = b"plain text"


def _found(raw: dict) -> FoundFace:
    return FoundFace(box=tuple(raw["box"]), score=raw["score"], size=raw["size"],
                     sharpness=raw["sharpness"], turn=raw["turn"], vector=tuple(raw["vector"]))


class _ServiceHost:
    """Answers as the service does: recorded bodies, or the reply `script` names."""

    async def start(self) -> None:
        self.script: tuple[int, object] | None = None
        self.delay = 0.0

        async def faces(request: web.Request) -> web.Response:
            data = await request.read()
            await asyncio.sleep(self.delay)
            if self.script is not None:
                status, body = self.script
                if isinstance(body, str):
                    return web.Response(status=status, text=body)
                return web.json_response(body, status=status)
            if data == WITH_FACES:
                return web.json_response(OK)
            if data.startswith(b"\xff\xd8\xff"):
                return web.json_response(NOTHING)
            return web.json_response({"status": "undecodable", "reason": "format"}, status=422)

        app = web.Application()
        app.router.add_post("/faces", faces)
        self._server = TestServer(app)
        await self._server.start_server()
        self.url = str(self._server.make_url("/"))
        self.finder = HttpFaceFinder(self.url, timeout_seconds=60)

    async def stop(self) -> None:
        await self._server.close()

    async def break_it(self) -> None:
        await self._server.close()


class _Fake:
    async def start(self) -> None:
        self.finder = FakeFaceFinder({WITH_FACES: tuple(_found(f) for f in OK["faces"])})

    async def stop(self) -> None:
        return None

    async def break_it(self) -> None:
        self.finder.down = True


@pytest.fixture
async def adapter():
    host = _ServiceHost()
    await host.start()
    yield host
    await host.stop()


@pytest.fixture(params=["service", "fake"])
async def finder(request):
    impl = {"service": _ServiceHost, "fake": _Fake}[request.param]()
    await impl.start()
    yield impl
    await impl.stop()


def test_every_implementation_satisfies_the_port() -> None:
    for impl in (HttpFaceFinder("http://face-recogniser:8000", timeout_seconds=1),
                 FakeFaceFinder()):
        assert isinstance(impl, FaceFinder), type(impl).__name__


async def test_a_picture_with_faces_answers_every_face_with_its_matcher(finder):
    result = await finder.finder.find_faces(WITH_FACES)
    assert result.status == "ok" and len(result.faces) == len(OK["faces"]) == 3
    assert result.fingerprint.startswith("sha256:") and result.reason is None
    assert all(len(face.vector) == 128 for face in result.faces)


async def test_a_picture_without_faces_is_nothing_found_from_a_named_matcher(finder):
    result = await finder.finder.find_faces(WITHOUT_FACES)
    assert (result.status, result.faces, result.reason) == ("nothing_found", (), None)
    assert result.fingerprint


async def test_bytes_that_are_not_a_picture_are_unavailable_not_nothing(finder):
    result = await finder.finder.find_faces(NOT_A_PICTURE)
    assert (result.status, result.reason) == ("unavailable", "undecodable")


async def test_a_stopped_service_is_unavailable(finder):
    await finder.break_it()
    result = await finder.finder.find_faces(WITH_FACES)
    assert (result.status, result.reason) == ("unavailable", "unreachable")


async def test_the_recorded_answer_is_read_exactly(adapter):
    result = await adapter.finder.find_faces(WITH_FACES)
    assert result.fingerprint == OK["version"]["fingerprint"] and not result.truncated
    assert [list(f.box) for f in result.faces] == [f["box"] for f in OK["faces"]]
    assert (result.width, result.height) == (OK["width"], OK["height"])
    assert list(result.faces[0].vector) == OK["faces"][0]["vector"]


@pytest.mark.parametrize(("status", "body", "reason"), [
    (413, {"status": "undecodable", "reason": "too_large"}, "too_large"),
    (422, {"status": "undecodable", "reason": "too_large"}, "too_large"),
    (422, {"status": "undecodable", "reason": "corrupt"}, "undecodable"),
    (503, {"status": "failed", "reason": "busy"}, "busy"),
    (503, {"status": "failed", "reason": "timeout"}, "timeout"),
    (503, {"status": "failed", "reason": "error"}, "failed"),
    (500, "<html>proxy error</html>", "failed"),
    (404, {"status": "not here"}, "bad_response"),
    (200, "not json", "bad_response"),
    (200, ["a", "list"], "bad_response"),
    (200, {**OK, "faces": [{**OK["faces"][0], "vector": [0.5] * 64}]}, "bad_response"),
    (200, {**OK, "faces": [{**OK["faces"][0], "box": [1, 2, 3]}]}, "bad_response"),
    (200, {**OK, "version": {}}, "bad_response"),
    (200, {**OK, "width": 0}, "bad_response"),
    (200, {k: v for k, v in OK.items() if k != "height"}, "bad_response"),
    (200, {**OK, "faces": []}, "bad_response"),
    (200, {**NOTHING, "faces": OK["faces"]}, "bad_response"),
    (200, {**OK, "faces": OK["faces"][:1] * 65}, "bad_response"),
    (200, json.dumps(OK) + " " * 1024 * 1024, "bad_response"),
    (200, "[" * 100_000, "bad_response"),
    (200, json.dumps({**OK, "faces": [{**OK["faces"][0], "size": 1}]}).replace(
        '"size": 1', '"size": 1e999'), "bad_response"),
    (200, {**OK, "faces": [{**OK["faces"][0], "score": float("nan")}]}, "bad_response"),
])
async def test_each_failure_maps_to_unavailable_with_its_reason(adapter, status, body, reason):
    adapter.script = (status, body)
    result = await adapter.finder.find_faces(WITH_FACES)
    assert (result.status, result.reason, result.faces) == ("unavailable", reason, ())


async def test_a_redirect_is_refused_and_the_picture_goes_nowhere_else(adapter):
    received = []

    async def elsewhere(request: web.Request) -> web.Response:
        received.append(await request.read())
        return web.json_response(OK)

    async def redirect(request: web.Request) -> web.Response:
        await request.read()
        return web.Response(status=307, headers={"Location": str(other.make_url("/faces"))})

    apps = web.Application(), web.Application()
    apps[0].router.add_post("/faces", elsewhere)
    apps[1].router.add_post("/faces", redirect)
    async with TestServer(apps[0]) as other, TestServer(apps[1]) as service:
        finder = HttpFaceFinder(str(service.make_url("/")), timeout_seconds=60)
        result = await finder.find_faces(WITH_FACES)
    assert (result.status, result.reason) == ("unavailable", "bad_response")
    assert received == []


async def test_a_slow_service_is_a_timeout(adapter):
    adapter.delay = 1.0
    slow = HttpFaceFinder(adapter.url, timeout_seconds=0.2)
    result = await slow.find_faces(WITH_FACES)
    assert (result.status, result.reason) == ("unavailable", "timeout")


async def test_logs_carry_the_reason_and_never_a_vector_or_box(adapter, caplog):
    caplog.set_level(logging.DEBUG)
    found = await adapter.finder.find_faces(WITH_FACES)
    adapter.script = (200, {**OK, "version": {}})
    await adapter.finder.find_faces(WITH_FACES)
    assert "face finder unavailable: bad_response" in caplog.text
    for face in found.faces:
        assert str(face.vector[0])[:8] not in caplog.text
        assert str(list(face.box)) not in caplog.text


def test_a_result_states_one_answer() -> None:
    face = _found(OK["faces"][0])
    with pytest.raises(ValueError):
        FaceResult("ok", faces=(), fingerprint="sha256:x", width=9, height=9)
    with pytest.raises(ValueError):
        FaceResult("nothing_found", faces=(face,), fingerprint="sha256:x", width=9, height=9)
    with pytest.raises(ValueError):
        FaceResult("nothing_found", fingerprint="sha256:x")
    with pytest.raises(ValueError):
        FaceResult("nothing_found")
    with pytest.raises(ValueError):
        FaceResult("unavailable", fingerprint="sha256:x", reason="failed")
    assert FaceResult("unavailable", reason="failed").faces == ()
