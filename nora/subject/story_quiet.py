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
from nora.infra.sql.bridge_store import WORK_TERMINAL, WORK_UNFINISHED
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
        """The first look due before then that nobody has asked for yet, once all that was said is
        admitted: a message owes its look from then on. No look is due by the real clock."""
        if not self._on:
            return None
        await self._none_left(_W.kind == "ingest", _W.state.in_(WORK_UNFINISHED))
        await self._due(sa.func.now() + sa.text("interval '10 years'"),
                        _W.id.not_in(self._taken))
        return min(await self._open(before, _W.state == "pending", _W.id.not_in(self._taken)),
                   key=lambda look: (look.at, look.work), default=None)

    async def _open(self, before: datetime, *which: sa.ColumnElement[bool]) -> list[DueLook]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                _W.id, _W.payload["message", "timestamp"].as_string().label("ms")).where(
                    _W.payload["occasion"].as_string() == QUIET_LOOK, *which))).all()
        due = [DueLook(row.id, datetime.fromtimestamp(int(row.ms) / 1000, UTC) + self._quiet)
               for row in rows]
        return [look for look in due if look.at < before]

    async def take(self, look: DueLook) -> None:
        """Its time has come: have the running queue take it, and wait until it has."""
        self._taken.add(look.work)
        await self._due(sa.func.now(), _W.id == look.work)
        await self._none_left(_W.id == look.work, _W.generation == 0)

    async def _none_left(self, *which: sa.ColumnElement[bool]) -> None:
        async with asyncio.timeout(self._seconds):
            while True:
                async with self._engine.connect() as conn:
                    if await conn.scalar(sa.select(_W.id).where(*which).limit(1)) is None:
                        return
                await asyncio.sleep(0.05)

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

    async def require_ended(self, since: datetime, until: datetime) -> None:
        """By the database: no look of this part is left, and none ran before its time in the
        story. One due later is the next part's."""
        if not self._on:
            return
        by_itself = await self._open(until, _W.generation > 0, _W.id.not_in(self._taken))
        if early := [look for look in by_itself if look.at >= since]:
            raise EvidenceError(f"story: {len(early)} looks at quiet rooms were taken before their "
                                f"time, the first due {min(look.at for look in early).isoformat()}")
        if left := await self._open(until, _W.state.in_(WORK_UNFINISHED)):
            raise EvidenceError(f"story: {len(left)} looks at quiet rooms never ended, the first "
                                f"due {min(look.at for look in left).isoformat()}")

    async def _due(self, at: sa.ColumnElement[datetime], which: sa.ColumnElement[bool]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(
                which, _W.payload["occasion"].as_string() == QUIET_LOOK, _W.state == "pending",
            ).values(due_at=at))
