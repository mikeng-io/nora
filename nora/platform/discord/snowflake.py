"""Read creation milliseconds directly from the Discord epoch and snowflake to keep datetime objects
out of parser protocols."""

from __future__ import annotations

DISCORD_EPOCH_MS = 1420070400000


def timestamp_ms(snowflake_id: int) -> int:
    return (snowflake_id >> 22) + DISCORD_EPOCH_MS
