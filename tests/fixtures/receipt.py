"""Rows a test inserts at once are stamped received now; align receipt with send time."""

import sqlalchemy as sa


async def received_when_sent(conn) -> None:
    for table in ("messages", "message_edit", "message_reaction"):
        await conn.execute(sa.text(
            f"UPDATE {table} SET created_at = to_timestamp(ts / 1000.0)::text"))  # noqa: S608
    await conn.execute(sa.text("UPDATE message_edit SET recorded_at = to_timestamp(ts / 1000.0)"))
