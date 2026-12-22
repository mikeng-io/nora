"""Publish change notices with the write that causes them, and listen for them on one connection.

`publish` runs inside the writer's transaction, so a rolled-back write sends nothing. The listener
holds one raw asyncpg connection outside SQLAlchemy's pools; its callback hands over and never
awaits, because a stalled listener fills Postgres's notify queue and fails every notifying commit.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import asyncpg  # type: ignore[import-untyped]  # asyncpg ships no type stubs
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.changes import (
    CHANGES_CHANNEL,
    Change,
    ChangeReceiver,
    decode_change,
    encode_change,
)

log = logging.getLogger("nora.infra.sql.changes")

_NOTIFY = sa.text("SELECT pg_notify(:channel, :payload)")


async def publish(conn: AsyncConnection, change: Change) -> None:
    """Queue `change` on the writer's open transaction; Postgres sends it only at commit."""
    await conn.execute(_NOTIFY, {"channel": CHANGES_CHANNEL, "payload": encode_change(change)})


def listen_dsn(url: str) -> str:
    """The plain `postgresql://` address asyncpg takes, from the engine's SQLAlchemy URL."""
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


Connect = Callable[[str], Awaitable[Any]]


LISTENER_NAME = "nora_changes"


async def _connect(dsn: str) -> Any:
    return await asyncpg.connect(dsn, server_settings={"application_name": LISTENER_NAME})


class ChangeListener:
    """LISTENs on one connection, checks it on an interval and reconnects with a bounded backoff.

    Asyncpg does not notice a connection that went silent, so a health query that does not
    answer in time counts as a lost connection, exactly like a terminated one."""

    def __init__(
        self,
        dsn: str,
        receiver: ChangeReceiver,
        *,
        health_interval: float,
        health_timeout: float,
        backoff: Sequence[float],
        connect: Connect = _connect,
    ) -> None:
        if health_interval <= 0 or health_timeout <= 0 or not backoff or min(backoff) <= 0:
            raise ValueError("listener intervals are positive and the backoff is not empty")
        self._dsn = dsn
        self._receiver = receiver
        self._health_interval = health_interval
        self._health_timeout = health_timeout
        self._backoff = tuple(backoff)
        self._connect = connect
        self._task: asyncio.Task[None] | None = None
        self._tried = asyncio.Event()

    async def start(self) -> None:
        """Listen in the background, returning once the first attempt listens or fails; streams
        are refused until it listens."""
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())
            await self._tried.wait()

    async def close(self) -> None:
        """Stop listening and close the connection; nothing of the listener outlives this."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        attempt = 0
        while True:
            if await self._listen_once():
                attempt = 0
            await asyncio.sleep(self._backoff[min(attempt, len(self._backoff) - 1)])
            attempt += 1

    async def _listen_once(self) -> bool:
        """Listen until the connection is lost; True when it listened at all."""
        conn: Any = None
        listening = False
        try:
            conn = await asyncio.wait_for(self._connect(self._dsn), self._health_timeout)
            lost = asyncio.Event()
            conn.add_termination_listener(lambda _conn: lost.set())
            await asyncio.wait_for(
                conn.add_listener(CHANGES_CHANNEL, self._heard), self._health_timeout,
            )
            listening = True
            self._receiver.listening(True)
            self._tried.set()
            while not lost.is_set():
                try:
                    await asyncio.wait_for(lost.wait(), self._health_interval)
                except TimeoutError:
                    await asyncio.wait_for(conn.fetchval("SELECT 1"), self._health_timeout)
            log.warning("change listener connection ended")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — any failure is a lost connection, retried
            log.warning("change listener connection lost: %s", type(exc).__name__)
        finally:
            self._tried.set()
            if listening:
                self._receiver.listening(False)
            if conn is not None:
                conn.terminate()
        return listening

    def _heard(self, _conn: Any, _pid: int, _channel: str, payload: str) -> None:
        change = decode_change(payload)
        if change is None:
            log.warning("change notice unreadable; open streams closed")
            self._receiver.missed()
            return
        self._receiver.received(change)
