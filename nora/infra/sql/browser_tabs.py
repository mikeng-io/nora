"""Track tab ownership without deleting history. Confirm guest closure before marking a row
closed because a failed close leaves the tab live.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.browser_tasks import (
    EXPIRED,
    OPEN,
    BrowserTab,
    normalise_tab,
)
from nora.domain.computer_events import ensure_utc_event
from nora.infra.sql.computer_rooms import names_only
from nora.infra.sql.schema import BROWSER_TASKS as T

_FIELDS = (
    "id", "scope", "task_id", "instance", "target_id", "status", "via",
    "last_url", "last_title", "detail", "created_at", "last_activity_at",
)


def _row(r: Row[*tuple[Any, ...]]) -> BrowserTab:
    return normalise_tab(BrowserTab(**{f: getattr(r, f) for f in _FIELDS}))


class SqlBrowserTabStore:
    """Satisfies `nora.domain.browser_tasks.BrowserTabStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def bind(self, tab: BrowserTab) -> BrowserTab:
        tab = normalise_tab(tab)
        async with self._engine.begin() as conn:
            await conn.execute(T.insert().values(
                **{f: getattr(tab, f) for f in _FIELDS}))
        return tab

    async def get(self, tab_id: UUID) -> BrowserTab | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(T).where(T.c.id == tab_id))).first()
        return _row(row) if row is not None else None

    async def for_scope(self, scope: str, *, limit: int) -> list[BrowserTab]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(T).where(T.c.scope == scope)
                .order_by(T.c.last_activity_at.desc()).limit(limit))).all()
        return [_row(r) for r in rows]

    async def for_rooms(
        self, *, scopes: Collection[str], rooms: Collection[str], limit: int,
    ) -> list[BrowserTab]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(T).where(T.c.scope.in_(scopes), names_only(T.c.detail["rooms"], rooms))
                .order_by(T.c.last_activity_at.desc()).limit(limit))).all()
        return [_row(r) for r in rows]

    async def for_task(self, scope: str, task_id: UUID) -> list[BrowserTab]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(T).where(T.c.scope == scope, T.c.task_id == task_id))).all()
        return [_row(r) for r in rows]

    async def open_for_scope(self, scope: str, *, instance: str) -> list[BrowserTab]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(T).where(
                    T.c.scope == scope, T.c.instance == instance,
                    T.c.status == OPEN))).all()
        return [_row(r) for r in rows]

    async def touch(self, tab_id: UUID, *, now: datetime,
                    url: str = "", title: str = "", segment_id: UUID | None = None,
                    rooms: Sequence[str] | None = None) -> None:
        now = ensure_utc_event(now, field="now")
        values: dict[str, Any] = {"last_activity_at": now}
        if url:
            values["last_url"] = url
        if title:
            values["last_title"] = title
        noted: dict[str, Any] = {}
        if segment_id is not None:
            noted["segment_id"] = str(segment_id)
        if rooms is not None:
            noted["rooms"] = list(rooms)
        if noted:
            values["detail"] = T.c.detail.op("||")(noted)
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.update(T).where(T.c.id == tab_id, T.c.status == OPEN)
                .values(**values))

    async def set_status(self, tab_id: UUID, *, status: str, now: datetime,
                         reason: str = "") -> None:
        now = ensure_utc_event(now, field="now")
        values: dict[str, Any] = {
            "status": status,
            "detail": T.c.detail.op("||")({
                "closed_at": now.isoformat(), "close_reason": reason}),
        }
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.update(T).where(T.c.id == tab_id).values(**values))

    async def open_scopes(self, *, limit: int) -> list[str]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(T.c.scope).where(T.c.status == OPEN)
                .distinct().limit(limit))).all()
        return [str(r.scope) for r in rows]

    async def expire_instance(self, *, scope: str, instance: str,
                              now: datetime) -> int:
        now = ensure_utc_event(now, field="now")
        async with self._engine.begin() as conn:
            result = await conn.execute(
                sa.update(T)
                .where(T.c.scope == scope, T.c.status == OPEN,
                       T.c.instance != instance)
                .values(status=EXPIRED, detail=T.c.detail.op("||")({
                    "closed_at": now.isoformat(), "close_reason": "the VM instance changed"}))
            )
        return int(result.rowcount or 0)
