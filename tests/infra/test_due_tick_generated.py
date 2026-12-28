"""The writable `due_tick` columns (node 18's contract: «choose one writable
eligibility authority: `due_tick`»): a real stored column every writer
names, bound to the requested instant by a CHECK so the timestamp stays
provenance and never a second deadline.

Both run against the migrated `clean_pg_url` schema, not a model of it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.ticks import due_tick_of_at, due_tick_of_ms
from nora.infra.sql import create_sql_engine
from nora.infra.sql.schema import REMINDERS, STIMULUS

NOW_MS = 1_790_000_000_000


def _at(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


async def test_the_stimulus_due_tick_is_the_signed_ceiling_or_refused(
    clean_pg_url: str,
) -> None:
    """`ceil(due_ms / 60000)` for SIGNED values: Postgres integer division
    truncates toward zero, so `(due_ms + 59999) / 60000` is wrong below the
    epoch and can overflow above it. The writer names the tick; the CHECK
    refuses any other — an off-by-one write is the failure the authority
    exists to exclude."""
    cases = [-2 * 60_000, -60_001, -60_000, -1, 0, 1, 59_999, 60_000,
             60_001, NOW_MS, NOW_MS + 1]
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            for i, due in enumerate(cases):
                await conn.execute(STIMULUS.insert().values(
                    unit="nora", kind="self", item="self", ref=f"ceil:{i}",
                    at_ms=0, due_ms=due, due_tick=due_tick_of_ms(due),
                    recorded_at=_at(0),
                ))
            # An undated row: NULL in, NULL out — and a tick on an undated
            # row is refused, never silently kept.
            await conn.execute(STIMULUS.insert().values(
                unit="nora", kind="message", item="message", ref="ceil:null",
                at_ms=0, due_ms=None, due_tick=None, recorded_at=_at(0),
            ))
            rows = (await conn.execute(
                sa.select(STIMULUS.c.due_ms, STIMULUS.c.due_tick)
            )).all()
        # Each refusal needs its own transaction: a refused statement aborts
        # the one it runs in.
        for bad in (
            {"unit": "nora", "kind": "self", "item": "self", "ref": "ceil:wrong",
             "at_ms": 0, "due_ms": 60_000, "due_tick": due_tick_of_ms(60_000) + 1,
             "recorded_at": _at(0)},
            {"unit": "nora", "kind": "message", "item": "message",
             "ref": "ceil:unticked", "at_ms": 0, "due_ms": None, "due_tick": 7,
             "recorded_at": _at(0)},
        ):
            with pytest.raises(sa.exc.DBAPIError):
                async with engine.begin() as conn:
                    await conn.execute(STIMULUS.insert().values(**bad))
    finally:
        await engine.dispose()
    for due_ms, due_tick in rows:
        expected = None if due_ms is None else due_tick_of_ms(due_ms)
        assert due_tick == expected, (due_ms, due_tick, expected)


async def test_the_reminder_due_tick_is_the_signed_ceiling_or_refused(
    clean_pg_url: str,
) -> None:
    """The timestamptz spelling of the same rule — pre-epoch and boundary
    `due_at` instants included — equals `due_tick_of_at`, and a NOT NULL
    authority never accepts NULL or a tick a millisecond early."""
    cases = [-60_001, -60_000, -1, 0, 1, 60_000, NOW_MS, NOW_MS + 30_000]
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            for due in cases:
                await conn.execute(REMINDERS.insert().values(
                    id=uuid4(), requester_person_id="p", platform="signal",
                    conversation_id="c", conversation_type="group",
                    text=str(due), created_at=_at(0), due_at=_at(due),
                    due_tick=due_tick_of_at(_at(due)), state="pending",
                ))
            rows = (await conn.execute(
                sa.select(REMINDERS.c.text, REMINDERS.c.due_tick)
                .where(REMINDERS.c.state == "pending")
            )).all()
        for bad_tick in (due_tick_of_at(_at(NOW_MS)) + 1, None):
            with pytest.raises(sa.exc.DBAPIError):
                async with engine.begin() as conn:
                    await conn.execute(REMINDERS.insert().values(
                        id=uuid4(), requester_person_id="p", platform="signal",
                        conversation_id="c", conversation_type="group",
                        text="bad", created_at=_at(0), due_at=_at(NOW_MS),
                        due_tick=bad_tick, state="pending",
                    ))
    finally:
        await engine.dispose()
    assert len(rows) == len(cases)
    for text, due_tick in rows:
        assert due_tick == due_tick_of_at(_at(int(text))), (text, due_tick)
