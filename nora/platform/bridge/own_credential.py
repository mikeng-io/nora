"""How a bridge comes by the credential it connects with when none stands in its own settings: it
asks Nora for its own on her private door (docs/design/system/connections.md#credentials).

Until there is one it waits, healthy. What it was given it keeps in memory alone, and it goes on
with that while Nora is away. A new one takes its place without a start of the process."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from nora.obs.logging import never_log

log = logging.getLogger("nora.platform.bridge.own_credential")

URL_ENV, CREDENTIAL_ENV = "NORA_BRIDGE_CONNECTION_URL", "NORA_BRIDGE_CONNECTION_CREDENTIAL"
_PATH = "/v1/system/own-credentials"
_TIMEOUT = aiohttp.ClientTimeout(total=15.0)
#: How soon one that waits asks again, one that runs, and one whose credential is the host's.
WAITING_SECONDS, RUNNING_SECONDS = 5.0, 15.0
#: What it says to hold where its own settings gave it one.
AT_HOST = "host"

Serving = Callable[[], Coroutine[Any, Any, None]]
ServingWith = Callable[[str], Coroutine[Any, Any, None]]
Sleep = Callable[[float], Awaitable[None]]


class NoraAwayError(Exception):
    """She did not say how it stands. Its text names neither address nor credential."""


@dataclass(frozen=True)
class Told:
    """`value` is there when it is another version than the one that was held."""

    state: str
    version: str | None = None
    value: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PrivateDoor:
    """Where Nora is asked, and what this bridge is known by there."""

    url: str
    credential: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> PrivateDoor | None:
        """None where the bridge was not told of one: then its own settings hold its credential."""
        url, credential = (env.get(name, "").strip() for name in (URL_ENV, CREDENTIAL_ENV))
        if bool(url) != bool(credential):
            raise SystemExit(f"{URL_ENV} and {CREDENTIAL_ENV} go together")
        return cls(url.rstrip("/"), credential) if url else None

    async def ask(self, held: str | None) -> Told:
        """How the credential stands. Raises `NoraAwayError` for anything but a clear answer."""
        try:
            async with (
                aiohttp.ClientSession(timeout=_TIMEOUT) as session,
                session.get(f"{self.url}{_PATH}", params={"version": held} if held else None,
                            headers={"Authorization": f"Bearer {self.credential}"},
                            allow_redirects=False) as response,
            ):
                status = response.status
                body = await response.json() if status == 200 else None
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise NoraAwayError(type(exc).__name__) from None
        if not isinstance(body, dict) or body.get("outcome") != "ok":
            raise NoraAwayError(f"answered {status}" if body is None else "said nothing of it")
        [item] = body["payload"]["items"]
        return Told(item["state"], item["version"], item["value"])


async def say_at_host(door: PrivateDoor, *, sleep: Sleep = asyncio.sleep) -> None:
    """Tell Nora now and then that this bridge runs with the host's, so that she offers no other."""
    while True:
        with contextlib.suppress(NoraAwayError):  # she is told the next time
            await door.ask(AT_HOST)
        await sleep(RUNNING_SECONDS)


async def serve_with_own(
    door: PrivateDoor, *, waiting: Serving, running: ServingWith, sleep: Sleep = asyncio.sleep,
) -> None:
    """Serve `waiting` until there is a credential and `running` with it, one after the other,
    until cancelled. A `running` that ends by itself ends this too."""
    held: str | None = None
    away = False
    now = asyncio.ensure_future(waiting())
    try:
        while True:
            try:
                told = await door.ask(held)
                away = False
            except NoraAwayError as exc:
                if not away:
                    log.warning("Nora does not say how this connection stands (%s)", exc)
                away, told = True, None
            if told is not None and told.state == "given" and told.value is not None:
                never_log(told.value)
                await _ended(now)
                held = told.version
                log.info("the credential of this connection was given")
                now = asyncio.ensure_future(running(told.value))
            elif told is not None and told.state != "given" and held is not None:
                await _ended(now)
                held = None
                log.info("this connection was %s", "paused" if told.state == "paused" else "ended")
                now = asyncio.ensure_future(waiting())
            pause = asyncio.ensure_future(sleep(WAITING_SECONDS if held is None
                                                else RUNNING_SECONDS))
            try:
                await asyncio.wait({now, pause}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                pause.cancel()
            if now.done():
                return await now
    finally:
        await _ended(now)


async def _ended(task: asyncio.Future[None]) -> None:
    """Stop it and wait until it let go of its port, its journal and the platform."""
    task.cancel()
    await asyncio.wait({task})
    if not task.cancelled() and (broke := task.exception()) is not None:
        log.warning("what ran before ended badly (%s)", type(broke).__name__)
