"""The HTTP surface: POST /faces with one image as the body, GET /health.

Three answers, never mixed: 200 with `ok` or `nothing_found` (the image was read), 413 or 422
with `undecodable` (the input is not a picture it reads), 503 with `failed` (the service could
not look). Logs carry the answer and its timing only: never bytes, a vector, a box or a count.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
from aiohttp import web

from facerec.engine import Engine, Reading, UndecodableError, check_pixel_cap, fingerprint
from facerec.models import verify

MAX_BODY_BYTES = 25 * 1024 * 1024
log = logging.getLogger("facerec")


class Recogniser:
    """At most `concurrency` images in work at once, each on its own engine and thread. A slot
    is held until the work really ends, even after its request timed out, so a slow image can
    never let more work run than the cap."""

    def __init__(self, models: Path, *, concurrency: int, threads: int,
                 timeout_seconds: float) -> None:
        verify(models)
        check_pixel_cap()
        cv2.setNumThreads(threads)
        self.version = fingerprint()
        self._engines: queue.SimpleQueue[Engine] = queue.SimpleQueue()
        for _ in range(concurrency):
            self._engines.put(Engine(models))
        self._pool = ThreadPoolExecutor(concurrency, thread_name_prefix="faces")
        self._slots = asyncio.Semaphore(concurrency)
        self._timeout = timeout_seconds

    def _read(self, data: bytes) -> Reading:
        engine = self._engines.get_nowait()
        try:
            return engine.read(data)
        finally:
            self._engines.put(engine)

    async def answer(self, data: bytes) -> tuple[int, dict]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout
        try:
            await asyncio.wait_for(self._slots.acquire(), self._timeout)
        except TimeoutError:
            return 503, {"status": "failed", "reason": "busy"}
        work = loop.run_in_executor(self._pool, self._read, data)
        work.add_done_callback(self._finished)
        try:
            reading = await asyncio.wait_for(asyncio.shield(work), deadline - loop.time())
        except TimeoutError:
            return 503, {"status": "failed", "reason": "timeout"}
        except UndecodableError as error:
            return 422, {"status": "undecodable", "reason": error.reason}
        except Exception as error:  # noqa: BLE001 -- a crafted image fails its request only
            log.warning("faces failed: %s", type(error).__name__)
            return 503, {"status": "failed", "reason": "error"}
        return 200, self._body(reading)

    def _finished(self, work: asyncio.Future) -> None:
        self._slots.release()
        if not work.cancelled():
            work.exception()  # retrieved, so a timed-out failure is not logged with its text

    def _body(self, reading: Reading) -> dict:
        return {
            "status": "ok" if reading.faces else "nothing_found",
            "width": reading.width,
            "height": reading.height,
            "truncated": reading.truncated,
            "faces": [
                {"box": list(f.box), "score": f.score, "size": f.size,
                 "sharpness": f.sharpness, "turn": f.turn, "vector": list(f.vector)}
                for f in reading.faces
            ],
            "version": self.version,
        }

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def app(recogniser: Recogniser) -> web.Application:
    async def faces(request: web.Request) -> web.Response:
        started = time.monotonic()
        try:
            if (request.content_length or 0) > MAX_BODY_BYTES:
                raise web.HTTPRequestEntityTooLarge(MAX_BODY_BYTES, request.content_length)
            data = await request.read()
        except web.HTTPRequestEntityTooLarge:
            status, body = 413, {"status": "undecodable", "reason": "too_large"}
        else:
            status, body = (await recogniser.answer(data) if data
                            else (422, {"status": "undecodable", "reason": "empty"}))
        log.log(logging.DEBUG if status == 200 else logging.WARNING, "faces %s %s %dms", body["status"], body.get("reason", "-"),
                (time.monotonic() - started) * 1000)
        return web.json_response(body, status=status)

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "version": recogniser.version})

    application = web.Application(client_max_size=MAX_BODY_BYTES)
    application.router.add_post("/faces", faces)
    application.router.add_get("/health", health)
    return application
