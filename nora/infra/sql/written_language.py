"""Read which language the people of a unit write in."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.written_language import written_language
from nora.infra.sql.schema import MESSAGES

#: So many of the newest messages show how a group writes now, and one long day does not turn it.
NEWEST = 1000


class SqlWrittenLanguage:
    def __init__(self, engine: AsyncEngine, otherwise: str) -> None:
        self._engine, self._otherwise = engine, otherwise

    async def __call__(
        self, unit: str, direct_room: tuple[str, str] | None = None, *, now: datetime,
    ) -> str:
        """The language of a direct room, or of the unit's other rooms where that room is not
        given or says too little. The operator's one answers for a unit that says too little."""
        m = MESSAGES.c
        rooms = [m.conversation_type == "group"]
        if direct_room is not None:
            rooms.insert(0, sa.and_(
                m.conversation_type == "dm",
                sa.tuple_(m.platform, m.conversation_id) == direct_room))
        async with self._engine.connect() as conn:
            for room in rooms:
                told = written_language((await conn.execute(sa.select(m.body).where(
                    m.unit == unit, room, m.is_nora == 0, m.person_id.is_not(None),
                    m.body.is_not(None), m.state == "live", m.exposure != "operator",
                    m.ts <= int(now.timestamp() * 1000),
                ).order_by(m.ts.desc()).limit(NEWEST))).scalars())
                if told is not None:
                    return told
        return self._otherwise
