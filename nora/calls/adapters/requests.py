"""Call requests: what a person asks for in a live call that the call cannot do itself. Each is an
ordinary turn of their portal room, owed durably, that answers the line it was asked in."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage
from nora.domain.spoken import spoken_envelope
from nora.infra.sql.bridge_store import WORK_TERMINAL
from nora.infra.sql.schema import BRIDGE_WORK

Owners = Callable[[str], Awaitable[frozenset[str]]]
"""The ids a person's portal room holds lines under."""


class CallRequests:
    def __init__(self, engine: AsyncEngine, *, owe: Callable[..., Awaitable[None]], lines: Any,
                 owners: Owners) -> None:
        self._engine, self._owe = engine, owe
        self._lines, self._owners = lines, owners

    async def ask(self, *, person_id: str, unit: str, pass_id: str, row_id: int,
                  text: str) -> str:
        """Record the request and the turn it is owed; the name to ask for its answer by."""
        tag = uuid.uuid4().hex[:12]
        message = NormalizedMessage(
            platform=PORTAL, conversation_id=person_id, conversation_type="dm",
            sender_id=person_id, sender_name=None, timestamp=int(time.time() * 1000), body=text,
            voice=True, raw=spoken_envelope(pass_id, 0), message_id=f"call:{pass_id}:asked:{tag}",
            admitted_unit=unit)
        async with self._engine.begin() as conn:
            await self._owe(conn, message, row_id, tag_id=tag)
        return tag

    async def answer(
        self, person_id: str, tag: str,
    ) -> tuple[Literal["waiting", "answered", "failed"], str | None]:
        """Where the turn of `ask` stands, and what she wrote once it has ended."""
        work = BRIDGE_WORK.c
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(work.id, work.state, work.created_at).where(
                work.kind == "turn", work.platform == PORTAL,
                work.conversation_id == person_id, work.payload["tag_id"].astext == tag,
            ))).one_or_none()
        if row is None:
            return "failed", None
        if row.state not in WORK_TERMINAL:
            return "waiting", None
        said = await self._lines.turn_lines(
            await self._owners(person_id), frozenset({row.id}),
            since_ms=int(row.created_at.timestamp() * 1000) - 60_000)
        text = "\n".join(hit.row.body for hit in said if hit.row.body and not hit.deleted)
        return ("answered", text) if text else ("failed", None)
