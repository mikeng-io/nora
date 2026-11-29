"""Shared stdio actuator for the managed portal browser driver."""

from __future__ import annotations

import asyncio
import json
import subprocess
from contextlib import suppress
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2] / "app"
DRIVER = APP_DIR / "e2e" / "managed-portal-driver.mjs"


class _Browser:
    """The stdio actuator: pytest sends one JSON command, gets one result back.

    Every round-trip goes through a worker thread so the test's event loop —
    which is serving the aiohttp boundary the Next server calls — never blocks.
    """

    def __init__(self) -> None:
        self._proc = subprocess.Popen(  # noqa: S603 -- fixed local node argv
            ["node", str(DRIVER)], cwd=str(APP_DIR),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self._seq = 0
        ready = json.loads(self._proc.stdout.readline())
        assert ready.get("ready"), "browser driver did not launch"

    async def cmd(self, **command) -> dict:
        self._seq += 1
        command["id"] = self._seq
        return await asyncio.wait_for(asyncio.to_thread(self._roundtrip, command), 300)

    def _roundtrip(self, command: dict) -> dict:
        self._proc.stdin.write(json.dumps(command) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise RuntimeError("browser driver exited mid-command")
        reply = json.loads(line)
        assert reply["id"] == command["id"]
        if not reply.get("ok"):
            raise AssertionError(
                f"browser command {command['cmd']} failed: {reply.get('error')}")
        return reply.get("result") or {}

    def close(self) -> None:
        with suppress(Exception):
            self._roundtrip({"id": 0, "cmd": "shutdown"})
        try:
            self._proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=15)

