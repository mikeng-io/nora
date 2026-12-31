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
from nora.infra.sql.bridge_store import WORK_UNFINISHED
from nora.infra.sql.schema import BRIDGE_WORK, TAG_TRACE
from nora.subject.eval_evidence import EvidenceError

_W = BRIDGE_WORK.c


@dataclass(frozen=True, slots=True)
class DueLook:
    work: int
    at: datetime
    state: str
    #: When its turn began, or it ended without one, by the story's clock.
    began: datetime | None


class QuietRooms:
    def __init__(self, engine: AsyncEngine, cfg: Config) -> None:
        queue = cfg.engagement.queue
        self._on, self._quiet = queue.look_when_quiet, timedelta(seconds=queue.quiet_seconds)
        self._engine, self._seconds = engine, cfg.llm.timeout_seconds + 60

    async def next(self, before: datetime) -> DueLook | None:
        """The first look due before then, once all that was said is admitted: a message owes its
        look from then on. No look is due by the real clock."""
        if not self._on:
            return None
        await self._none_left(_W.kind == "ingest", _W.state.in_(WORK_UNFINISHED))
        await self._due(sa.func.now() + sa.text("interval '10 years'"), _W.state == "pending")
        waiting = [look for look in await self._looks() if look.state == "pending"]
        return min((look for look in waiting if look.at < before),
                   key=lambda look: (look.at, look.work), default=None)

    async def take(self, look: DueLook) -> None:
        """Its time has come: have the running queue take it, and wait until it has."""
        await self._due(sa.func.now(), _W.id == look.work)
        await self._none_left(_W.id == look.work, _W.generation == 0)

    async def ended(self, look: DueLook) -> None:
        await self._none_left(_W.id == look.work, _W.state.in_(WORK_UNFINISHED))

    async def require_ended(self, until: datetime) -> None:
        """By the database: no look due until then is left, and none of any time ran before it."""
        looks = await self._looks() if self._on else []
        for fault, found in (
            ("taken before their time", [k for k in looks if k.began and k.began < k.at]),
            ("never ended", [k for k in looks if k.at < until and k.state in WORK_UNFINISHED]),
        ):
            if found:
                raise EvidenceError(f"story: {len(found)} looks at quiet rooms were {fault}, the "
                                    f"first due {min(k.at for k in found).isoformat()}")

    async def _looks(self) -> list[DueLook]:
        said = _W.payload["message", "timestamp"].as_string()
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                _W.id, _W.state, _W.completed_at, said.label("said"), TAG_TRACE.c.started_at,
            ).select_from(BRIDGE_WORK.outerjoin(
                TAG_TRACE, TAG_TRACE.c.tag_id == _W.payload["tag_id"].as_string(),
            )).where(_W.kind == QUIET_LOOK))).all()
        return [DueLook(row.id, _time(row.said) + self._quiet, row.state,
                        _time(row.started_at) if row.started_at else row.completed_at)
                for row in rows]

    async def _due(self, at: sa.ColumnElement[datetime], which: sa.ColumnElement[bool]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(
                _W.kind == QUIET_LOOK, which).values(due_at=at))

    async def _none_left(self, *which: sa.ColumnElement[bool]) -> None:
        async with asyncio.timeout(self._seconds):
            while True:
                async with self._engine.connect() as conn:
                    if await conn.scalar(sa.select(_W.id).where(*which).limit(1)) is None:
                        return
                await asyncio.sleep(0.05)


def _time(ms: str | int) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, UTC)
