"""What each platform itself calls a room or a server, as last seen when its members were read.

One row for each, changed in place: only the web app shows it, and Nora's own words for a room
stay its label."""

from __future__ import annotations

from collections.abc import Mapping

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.metadata import METADATA

__all__ = ["ROOM_NAME", "SqlRoomNames"]

#: `chat_id` is the platform's id for the room, or on Discord also the id of a server alone.
ROOM_NAME = sa.Table(
    "room_name",
    METADATA,
    sa.Column("platform", sa.Text, primary_key=True),
    sa.Column("chat_id", sa.Text, primary_key=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.CheckConstraint("btrim(name) <> ''", name="room_name_said_check"),
)


class SqlRoomNames:
    """Writes and reads `room_name`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record(self, platform: str, names: Mapping[str, str]) -> None:
        """Keep the newest name of each chat; a name that did not change is left as it is."""
        if not names:
            return
        insert = pg_insert(ROOM_NAME)
        async with self._engine.begin() as conn:
            await conn.execute(
                insert.on_conflict_do_update(
                    index_elements=[ROOM_NAME.c.platform, ROOM_NAME.c.chat_id],
                    set_={"name": insert.excluded.name, "seen_at": sa.func.clock_timestamp()},
                    where=ROOM_NAME.c.name.is_distinct_from(insert.excluded.name),
                ),
                [{"platform": platform, "chat_id": chat_id, "name": name}
                 for chat_id, name in sorted(names.items())])

    async def last_seen(self) -> dict[tuple[str, str], str]:
        """Every name by platform and chat id; a failed read raises."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                ROOM_NAME.c.platform, ROOM_NAME.c.chat_id, ROOM_NAME.c.name))).all()
        return {(row.platform, row.chat_id): row.name for row in rows}
