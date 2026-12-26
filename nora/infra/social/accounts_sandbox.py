"""Reach OpenCLI in the accounts sandbox (docs/design/social/accounts.md), and have the sandbox
started again when its browser no longer answers.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal

import aiohttp

log = logging.getLogger("nora.social.accounts")

#: OpenCLI's and our own words for a browser that gave no answer; every other failure is the site's.
_SILENT = frozenset({None, 69})
#: A page of posts is far below it; the sandbox runs strangers' pages, so its answer is bounded.
_MAX_ANSWER = 10_000_000

Health = Literal["unknown", "ok", "restarting", "unavailable"]


def _cookies(out: str) -> dict[str, bool]:
    # OpenCLI ends well over a frozen browser too, and then calls every site an error. Only a
    # session that is there or is not there was read from the browser.
    try:
        return {str(row["site"]): row["logged_in"] for row in json.loads(out)["data"]
                if isinstance(row["logged_in"], bool)}
    except (ValueError, KeyError, TypeError):
        return {}


class AccountsSandbox:
    """The bridge's `Runner` for the sandbox: argv in, (exit status, stdout, stderr) out."""

    def __init__(
        self, *, url: str, credential: str, check_seconds: float = 20.0,
        start_seconds: float = 120.0, poll_seconds: float = 8.0,
    ) -> None:
        self._url = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {credential}"}
        self._check_seconds = check_seconds
        self._start_seconds = start_seconds
        self._poll_seconds = poll_seconds
        self._repair: asyncio.Task[None] | None = None
        self.health: Health = "unknown"

    async def __call__(
        self, argv: list[str], timeout_seconds: float,
    ) -> tuple[int | None, str, str]:
        # The sandbox ends the command itself; the margin is for its answer to arrive.
        code, out, err = await self._ask(
            "/run", {"args": argv, "seconds": timeout_seconds}, timeout_seconds + 5)
        if code is None and err == "busy":
            log.warning("the accounts sandbox was busy with other reads")
        elif code in _SILENT:
            self._look()
        else:
            self.health = "ok"
        return code, out, err

    async def _ask(
        self, path: str, body: dict[str, Any], seconds: float,
    ) -> tuple[int | None, str, str]:
        try:
            said = await self._post(path, body, seconds)
            code, out, err = said["code"], said["out"], said["err"]
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as exc:
            log.warning("the accounts sandbox did not answer: %s", type(exc).__name__)
            return None, "", ""
        if not (code is None or type(code) is int) or not isinstance(out, str):
            log.warning("the accounts sandbox gave an answer of another shape")
            return None, "", ""
        return code, out, str(err)

    async def _post(self, path: str, body: dict[str, Any], seconds: float) -> dict[str, Any]:
        timeout = aiohttp.ClientTimeout(total=seconds)
        async with (
            aiohttp.ClientSession(timeout=timeout, headers=self._headers) as session,
            session.post(self._url + path, json=body, allow_redirects=False) as response,
        ):
            if response.status not in (200, 202):
                raise ValueError(f"status {response.status}")
            held = bytearray()
            async for part in response.content.iter_chunked(65_536):
                held += part
                if len(held) > _MAX_ANSWER:
                    raise ValueError("too long")
            said = json.loads(held)
        if not isinstance(said, dict):
            raise ValueError("not an object")
        return said

    def _look(self) -> None:
        """Repair beside the read that failed: whoever asked is told now, not in two minutes."""
        if self._repair is None or self._repair.done():
            self._repair = asyncio.create_task(self._check_and_restart())

    async def _answers(self) -> bool:
        return bool(await self._session_cookies())

    async def _session_cookies(self) -> dict[str, bool]:
        code, out, _ = await self._ask("/check", {}, self._check_seconds)
        return _cookies(out) if code == 0 else {}

    async def cookies(self) -> dict[str, bool]:
        """Which sites hold a session cookie, none that could not be read. A silent browser is
        looked after as for a read."""
        found = await self._session_cookies()
        if found:
            self.health = "ok"
        else:
            self._look()
        return found

    async def _check_and_restart(self) -> None:
        # Twice, because a browser that is only starting is silent too.
        if await self._answers() or (
                await asyncio.sleep(self._poll_seconds, True) and await self._answers()):
            self.health = "ok"
            return
        if self.health == "unavailable":
            # It was started again already and that did not help; again would not either. A read or
            # a check that is answered opens the way for the next time.
            return
        log.warning("the accounts sandbox is silent; asking for a restart")
        self.health = "restarting"
        try:
            await self._post("/restart", {}, self._check_seconds)
        except (aiohttp.ClientError, TimeoutError, ValueError):
            # Its own service on the host watches for this and starts it without being asked.
            log.warning("the accounts sandbox could not be asked for a restart")
        ends = asyncio.get_running_loop().time() + self._start_seconds
        while asyncio.get_running_loop().time() < ends:
            await asyncio.sleep(self._poll_seconds)
            if await self._answers():
                self.health = "ok"
                log.info("the accounts sandbox answers again")
                return
        self.health = "unavailable"
        log.error("the accounts sandbox stays silent after a restart")

    async def close(self) -> None:
        if self._repair is not None:
            self._repair.cancel()
            await asyncio.gather(self._repair, return_exceptions=True)
