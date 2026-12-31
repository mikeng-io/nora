"""The looks Nora takes at a room of a story that went quiet, each at the story's time. The queue
they wait in is due by the real clock, which a story outruns, so each is made due when its time has
come."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.config import Config
from nora.domain.engagement import QUIET_LOOK
from nora.infra.sql.bridge_store import WORK_TERMINAL
from nora.infra.sql.schema import BRIDGE_WORK
from nora.subject.eval_evidence import EvidenceError

_W = BRIDGE_WORK.c


@dataclass(frozen=True, slots=True)
class DueLook:
    work: int
    at: datetime


class QuietRooms:
    def __init__(self, engine: AsyncEngine, cfg: Config) -> None:
        queue = cfg.engagement.queue
        self._on, self._quiet = queue.look_when_quiet, timedelta(seconds=queue.quiet_seconds)
        self._engine, self._seconds = engine, cfg.llm.timeout_seconds + 60
        self._taken: set[int] = set()

    async def next(self, before: datetime) -> DueLook | None:
        """The first look due before then that nobody has asked for yet."""
        if not self._on:
            return None
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                _W.id, _W.payload["message", "timestamp"].as_string().label("ms")).where(
                    _W.payload["occasion"].as_string() == QUIET_LOOK, _W.state == "pending",
                    _W.id.not_in(self._taken)))).all()
        due = [DueLook(row.id, datetime.fromtimestamp(int(row.ms) / 1000, UTC) + self._quiet)
               for row in rows]
        return min((look for look in due if look.at < before),
                   key=lambda look: (look.at, look.work), default=None)

    async def take(self, look: DueLook) -> None:
        """Its time has come: have the running queue take it."""
        self._taken.add(look.work)
        await self._due(sa.func.now(), _W.id == look.work)

    async def ended(self, look: DueLook) -> None:
        async with asyncio.timeout(self._seconds):
            while True:
                async with self._engine.connect() as conn:
                    state = await conn.scalar(sa.select(_W.state).where(_W.id == look.work))
                if state in ("failed_retained", "uncertain"):
                    raise EvidenceError(f"story: a look at a quiet room ended {state}")
                if state in WORK_TERMINAL:
                    return
                await asyncio.sleep(0.05)

    async def keep(self) -> None:
        """Leave what is due later to the part after this one, however long that is from now."""
        if self._on:
            await self._due(sa.func.now() + sa.text("interval '10 years'"),
                            _W.id.not_in(self._taken))

    async def _due(self, at: sa.ColumnElement[datetime], which: sa.ColumnElement[bool]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(
                which, _W.payload["occasion"].as_string() == QUIET_LOOK, _W.state == "pending",
            ).values(due_at=at))
