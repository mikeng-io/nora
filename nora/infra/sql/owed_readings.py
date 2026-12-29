"""The mark of an owed reading, the `reading` key of a media object's provenance. The write that
stores a reading removes it (`SqlMediaObjectStore.comprehend`)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.media import CONTENT_LABELS
from nora.domain.owed_readings import OwedReading, Turn
from nora.infra.sql.graph_revocations import visible_media
from nora.infra.sql.item_registration import of_units_on
from nora.infra.sql.schema import MEDIA_OBJECTS

_M = MEDIA_OBJECTS.c
_MARK = _M.provenance["reading"]
_STATE = _MARK["state"].astext
_LABEL = _MARK["label"].astext
_LOOKS = sa.func.coalesce(_MARK["looks"].astext.cast(sa.Integer), 0)
_DUE_MS = _MARK["due_ms"].astext.cast(sa.BigInteger)
_SINCE_MS = _MARK["since_ms"].astext.cast(sa.BigInteger)


def _unread(label: sa.ColumnElement[str]) -> sa.ColumnElement[bool]:
    """A voice note's words are stored as it arrives, so they alone are not a reading of it."""
    return sa.and_(_M.title == "", _M.description == "",
                   sa.or_(_M.content == "", label.in_(sorted(CONTENT_LABELS))))


def _due(now_ms: int) -> sa.ColumnElement[bool]:
    return sa.and_(_STATE.in_(("owed", "reading")), now_ms >= _DUE_MS, _unread(_LABEL))


def _marked(mark: sa.ColumnElement[Any]) -> sa.ColumnElement[Any]:
    """The provenance with these fields set in its mark and everything else kept."""
    held = sa.func.coalesce(_MARK, sa.cast({}, pg.JSONB))
    return _M.provenance.op("||")(sa.func.jsonb_build_object("reading", held.op("||")(mark)))


class SqlOwedReadings:
    """Satisfies `nora.domain.owed_readings.OwedReadings`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def owe(
        self, *, sha256: str, label: str, platform: str, conversation_id: str, now_ms: int,
        most_looks: int, unit: str | None,
    ) -> None:
        mark = sa.cast({
            "state": "owed", "label": label, "platform": platform,
            "conversation_id": conversation_id, "unit": unit, "since_ms": now_ms, "due_ms": now_ms,
        }, pg.JSONB).op("||")(sa.func.jsonb_build_object(
            "looks", sa.func.least(_LOOKS, most_looks)))
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(MEDIA_OBJECTS).where(
                _M.sha256 == sha256, _unread(sa.literal(label)),
                sa.or_(_STATE.is_distinct_from("reading"), now_ms >= _DUE_MS),
            ).values(provenance=_marked(mark)))

    async def take_turn(
        self, *, sha256: str, now_ms: int, until_ms: int, look: bool,
    ) -> Turn | None:
        mark = sa.cast({"state": "reading", "due_ms": until_ms}, pg.JSONB).op("||")(
            sa.func.jsonb_build_object("looks", _LOOKS + int(look)))
        async with self._engine.begin() as conn:
            row = (await conn.execute(sa.update(MEDIA_OBJECTS).where(
                _M.sha256 == sha256, _due(now_ms),
            ).values(provenance=_marked(mark)).returning(
                _LOOKS.label("looks"), _SINCE_MS.label("since_ms"),
            ))).one_or_none()
        return None if row is None else Turn(row.looks, row.since_ms, until_ms)

    async def put_back(
        self, *, sha256: str, until_ms: int, reason: str, due_ms: int | None,
    ) -> None:
        mark = sa.cast({
            "state": "gave_up" if due_ms is None else "owed", "reason": reason, "due_ms": due_ms,
        }, pg.JSONB)
        async with self._engine.begin() as conn:
            # The turn's end fences out a reader whose turn ran out and went to another.
            await conn.execute(sa.update(MEDIA_OBJECTS).where(
                _M.sha256 == sha256, _STATE == "reading", until_ms == _DUE_MS,
            ).values(provenance=_marked(mark)))

    async def due_readings(self, *, now_ms: int, limit: int) -> tuple[OwedReading, ...]:
        unit = _MARK["unit"].astext
        # ponytail: the mark names the unit that was sent the file last. Another that has it too
        # waits with one that is off, or until it is sent again; else this read asks the graph.
        # ponytail: scans the table once a look; past a few million rows, index the mark.
        statement = sa.select(
            _M.sha256, _M.media_type, _M.size, _M.content, _LABEL.label("label"),
            _MARK["platform"].astext.label("platform"),
            _MARK["conversation_id"].astext.label("conversation_id"),
            unit.label("unit"),
        ).where(
            _due(now_ms), visible_media(),
            sa.or_(unit.is_(None), of_units_on(self._engine, unit)),
        ).order_by(_DUE_MS, _M.sha256).limit(limit)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(statement)).all()
        return tuple(OwedReading(
            sha256=row.sha256, media_type=row.media_type, size=row.size, label=row.label,
            platform=row.platform, conversation_id=row.conversation_id, content=row.content,
            unit=row.unit,
        ) for row in rows)
