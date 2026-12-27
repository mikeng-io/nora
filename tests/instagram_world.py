"""The Instagram bridge whole: its own program over a real Postgres, in a process of its own, with
the stand-in for Instagram that its Go tests build in."""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from tests.bridge_worlds import _GOOD, _NARROW, _OTHER, ROOMS, World

SOURCE = Path(__file__).resolve().parents[1] / "deploy/instagram-bridge"
#: The chat and the member of internal/gateway/instameow/fakeig.
ROOM, SENDER = "100000000000042", "100000000000002"
ROOMS.setdefault("instagram", ROOM)


def build(directory: Path) -> Path:
    """The bridge with its stand-in, as `go test` builds it."""
    program, go = directory / "instagram-bridge", shutil.which("go")
    assert go is not None
    subprocess.run([go, "test", "-c", "-o", str(program), "./cmd/instagram-bridge"],  # noqa: S603
                   cwd=SOURCE, check=True)
    return program


def _free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


class InstagramWorld(World):
    platform = "instagram"

    def __init__(self, database_url: str, kept: Path, program: Path, redis_url: str) -> None:
        super().__init__(database_url, kept)
        self.program, self.redis_url = program, redis_url
        self.happened: list[dict[str, Any]] = []
        self.arrivals: list[dict[str, Any]] = []
        self.settings: dict[str, str] = {}
        self.process: subprocess.Popen[bytes] | None = None
        self.log = kept / "bridge.log"

    async def open_platform(self) -> None:
        async def _happened(request: web.Request) -> web.Response:
            self.happened.append(await request.json())
            return web.Response()

        async def _arrivals(_request: web.Request) -> web.Response:
            return web.json_response(self.arrivals)

        async def _is_effect(request: web.Request) -> bool:
            return request.path == "/happened"

        app = web.Application()
        app.router.add_post("/happened", _happened)
        app.router.add_get("/arrivals", _arrivals)
        self.platform_url = await self.serve(self.outside.over(app, _is_effect))

    def arrive(self, name: str, text: str, room: str = ROOM) -> None:
        """Somebody writes `text`; the bridge is told of it, and again after each start."""
        self.arrivals.append({"id": f"mid.${name}", "room": room, "sender": int(SENDER),
                              "text": text, "at": int(time.time() * 1000)})

    def session(self, what: str) -> None:
        """The socket is `lost` or `back`, or the account is `signed out`."""
        self.arrivals.append({"session": what})

    async def start(self) -> str:
        """Kill the process there is, in the middle of whatever it does, and start one anew."""
        await self._end_bridge()
        # The bridge of a set-up account: its cookies lie there, signed in or not.
        kept = self.kept / "session"
        kept.mkdir(mode=0o700, exist_ok=True)
        (kept / "cookies.json").touch(mode=0o600)
        port = _free_port()
        separator = "&" if "?" in self.database_url else "?"
        environment = {
            "PATH": os.environ["PATH"], "HOME": str(self.kept),
            "NORA_TEST_OUTSIDE": self.platform_url, "NORA_TEST_ANOTHER_RECOGNISER": _OTHER,
            "NORA_BRIDGE_RECOGNISER": _GOOD, "NORA_BRIDGE_PROJECTION_RECOGNISER": _NARROW,
            "NORA_BRIDGE_ACCOUNT_KEY": "acct-1", "NORA_BRIDGE_CORRELATION_KEY": "ab" * 32,
            "NORA_BRIDGE_JOURNAL": str(self.kept / "journal" / "instagram.jsonl"),
            "NORA_BRIDGE_PROJECTION_DIR": str(self.kept), "NORA_REDIS_URL": self.redis_url,
            "DATABASE_URL": f"{self.database_url}{separator}pool_max_conns=4", **self.settings}
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(  # noqa: S603, ASYNC220 — a program of ours
                [str(self.program), "--port", str(port), "--session", str(self.kept / "session")],
                env=environment, stdout=log, stderr=log)
        address = f"http://127.0.0.1:{port}"
        async with asyncio.timeout(20), aiohttp.ClientSession() as anybody:
            while True:
                try:
                    async with anybody.get(f"{address}/live") as live:
                        if live.status == 200:
                            return address
                except aiohttp.ClientConnectionError:
                    assert self.process.poll() is None, self.log.read_text()
                await asyncio.sleep(0.02)

    async def _end_bridge(self) -> None:
        if self.process is not None:
            self.process.kill()
            await asyncio.to_thread(self.process.wait)
            self.process = None
        self.outside.ended.set()
        self.outside.ended = asyncio.Event()
