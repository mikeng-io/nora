"""The lines of a live call in the record (docs/design/voice/live-call.md «What stays»). Each is a
row of its person's portal room from its first words on, named `call:<pass>:<n>`, and is settled in
place when it ends. A line that nobody settled is closed as cut off with its call's deed."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import line_change
from nora.domain.lineage import PORTAL
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.domain.spoken import (
    SPOKEN_KEY,
    call_handle,
    camera_on,
    spoken_envelope,
    spoken_state,
)
from nora.infra.sql.changes import publish
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import MESSAGES

_M = MESSAGES.c


@dataclass(frozen=True, slots=True)
class CallLine:
    """One line of a call as its deed counts it."""

    row_id: int
    graph_id: str
    is_nora: bool
    heard: bool
    identities: tuple[str, ...]
    asserted_at: Any
    #: Whether the camera was on while it was said; None where that is not known.
    camera: bool | None = None


def _of_call(room: str, pass_id: str) -> tuple[sa.ColumnElement[bool], ...]:
    return (_M.platform == PORTAL, _M.conversation_id == room,
            _M.platform_message_id.startswith(call_handle(pass_id, ""), autoescape=True))


async def settle_line_in(
    conn: AsyncConnection, row_id: int, *, body: str | None,
    state: Literal["settled", "cut_off"], camera: bool | None, heard: bool = True,
) -> bool:
    """End an open line with the words it holds for good, where None keeps those it began with, and
    with what is known of its `camera`, where None is nothing. A line of hers of which nothing was
    `heard` was not said. False when it had ended before or was withdrawn."""
    exchanges = SqlExchanges()
    old_ts = await exchanges.lock_message(conn, row_id)
    row = (await conn.execute(sa.select(
        _M.raw_json, _M.is_nora, _M.direct_owner,
    ).where(_M.id == row_id, graph_visible(MESSAGES)).with_for_update())).one_or_none()
    if row is None or spoken_state(row.raw_json) != "open":
        return False
    raw = json.loads(row.raw_json)
    mark = {**raw[SPOKEN_KEY], "state": state, "camera": camera}
    raw[SPOKEN_KEY] = {name: value for name, value in mark.items() if value is not None}
    said = heard or not row.is_nora
    values: dict[str, Any] = {
        "raw_json": json.dumps(raw),
        "delivery_status": (DeliveryStatus.SENT if said else DeliveryStatus.WITHHELD).value,
    }
    if body is not None:
        values["body"] = body
    await conn.execute(sa.update(MESSAGES).where(_M.id == row_id).values(**values))
    await exchanges.refresh_message(conn, row_id, old_ts=old_ts)
    if row.direct_owner is not None:
        await publish(conn, line_change(row.direct_owner))
    return True


async def heard_line_in(conn: AsyncConnection, row_id: int, body: str) -> None:
    """An open line of hers is being heard: it was said, as far as `body`."""
    exchanges = SqlExchanges()
    old_ts = await exchanges.lock_message(conn, row_id)
    raw_json = await conn.scalar(sa.select(_M.raw_json).where(
        _M.id == row_id, _M.is_nora == 1, graph_visible(MESSAGES)).with_for_update())
    if spoken_state(raw_json) != "open":
        return
    await conn.execute(sa.update(MESSAGES).where(_M.id == row_id).values(
        body=body, delivery_status=DeliveryStatus.SENT.value))
    await exchanges.refresh_message(conn, row_id, old_ts=old_ts)


async def close_open_lines(conn: AsyncConnection, room: str, pass_id: str) -> int:
    """Settle as cut off whatever a call left open, and say how many lines that was. One of hers
    that nobody is known to have heard was not said, and a camera that was off when a line began
    may have come on since."""
    left = (await conn.execute(sa.select(_M.id, _M.raw_json, _M.delivery_status).where(
        *_of_call(room, pass_id), graph_visible(MESSAGES)).order_by(_M.id))).all()
    ended = [await settle_line_in(conn, row.id, body=None, state="cut_off",
                                  camera=camera_on(row.raw_json) or None,
                                  heard=row.delivery_status == DeliveryStatus.SENT.value)
             for row in left if spoken_state(row.raw_json) == "open"]
    return sum(ended)


async def call_lines(
    conn: AsyncConnection, unit: str, room: str, pass_id: str,
) -> tuple[CallLine, ...]:
    """What was said in a call and may still be read, in order."""
    rows = await conn.execute(sa.select(
        _M.id, _M.graph_id, _M.is_nora, _M.delivery_status, _M.identities, _M.asserted_at,
        _M.raw_json,
    ).where(*_of_call(room, pass_id), _M.unit == unit, _M.graph_id.is_not(None),
            _M.hidden_at.is_(None), _M.delivery_status != DeliveryStatus.WITHHELD.value,
            graph_visible(MESSAGES)).order_by(_M.ts, _M.id))
    return tuple(CallLine(
        row.id, row.graph_id, bool(row.is_nora),
        row.delivery_status == DeliveryStatus.SENT.value, tuple(row.identities or ()),
        row.asserted_at, camera_on(row.raw_json)) for row in rows)


class SqlSpokenLines:
    """Writes the lines of a live call: a row at its first words, that row's end when it ends.
    None of them wakes her: the call's deed does, once, with all of them."""

    def __init__(self, records: Any, engine: AsyncEngine, *, nora_sender: str,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._records, self._engine = records, engine
        self._nora, self._clock = nora_sender, clock

    async def write_line(self, person_id: str, unit: str, pass_id: str, ordinal: int,
                         by: Literal["person", "nora"], text: str,
                         camera: bool | None) -> int:
        hers = by == "nora"
        row_id: int = await self._records.append(
            message=NormalizedMessage(
                platform=PORTAL, conversation_id=person_id, conversation_type="dm",
                sender_id=self._nora if hers else person_id, sender_name=None,
                timestamp=int(self._clock().timestamp() * 1000), body=text, voice=True,
                raw=spoken_envelope(pass_id, ordinal, camera=camera),
                message_id=call_handle(pass_id, ordinal), admitted_unit=unit),
            is_nora=hers, person_id=None if hers else person_id,
            # Hers is not said until something of it was heard.
            delivery_status=DeliveryStatus.PENDING if hers else DeliveryStatus.SENT,
            owner_required=True, stimulate=False)
        return row_id

    async def heard_line(self, row_id: int, text: str) -> None:
        async with self._engine.begin() as conn:
            await heard_line_in(conn, row_id, text)

    async def close_line(
        self, row_id: int, *, text: str | None, cut_off: bool, heard: bool, camera: bool | None,
    ) -> None:
        async with self._engine.begin() as conn:
            await settle_line_in(conn, row_id, body=text, heard=heard, camera=camera,
                                 state="cut_off" if cut_off else "settled")
