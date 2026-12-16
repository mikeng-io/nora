"""Rosters rebuilt from messages for the time before recording began.

Membership is the visible non-Nora speakers of the 90 days up to an instant,
grouped by person under their last name; rows are marked rebuilt, end before
a room's first live row and are written only into an eval database.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.ports import Roster
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_RESTORE_REVOCATION
from nora.infra.sql.history import append_only_as_of
from nora.infra.sql.room_roster import ROOM_ROSTER, SqlRoomRosterStore
from nora.infra.sql.schema import MESSAGES
from scripts.rebuild_room_rosters import WINDOW_MS, main, rebuild, require_eval_database
from tests.infra.test_item_registration import _registration

DAY0 = datetime(2026, 9, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    db = create_sql_engine(clean_pg_url)
    db.update_execution_options(item_registration=_registration())
    try:
        yield db
    finally:
        await db.dispose()


async def _say(engine: Any, room: str, at: datetime, sender: str, name: str | None = None, *,
               person: str | None = None, nora: bool = False, hidden: bool = False,
               platform: str = "discord") -> int:
    async with engine.begin() as conn:
        return (await conn.execute(sa.insert(MESSAGES).values(
            platform=platform, conversation_id=room, conversation_type="group",
            sender_id=sender, sender_name=name, person_id=person, ts=_ms(at),
            body="generated message", is_nora=int(nora),
            hidden_at=_ms(at) + 1 if hidden else None,
        ).returning(MESSAGES.c.id))).scalar_one()


async def _rows(engine: Any, room: str) -> list[Any]:
    async with engine.connect() as conn:
        return (await conn.execute(
            sa.select(ROOM_ROSTER).where(ROOM_ROSTER.c.conversation_id == room)
            .order_by(ROOM_ROSTER.c.observed_at)
        )).all()


@pytest.fixture
async def seeded(engine: Any) -> Any:
    """g1: three days with a silent middle day, a rename, a hidden and a revoked
    sender, and Nora. g2: a live row on day 1. g3: one speaker who ages out."""
    await _say(engine, "g1", DAY0 + 10 * HOUR, "+85200000001", "Ana", person="ana")
    await _say(engine, "g1", DAY0 + 11 * HOUR, "+85200000002", "Bo")
    revoked = await _say(engine, "g1", DAY0 + 12 * HOUR, "+85200000006", "Rev")
    await _say(engine, "g1", DAY0 + 2 * DAY + 9 * HOUR, "aci-ana", "Ana R", person="ana")
    await _say(engine, "g1", DAY0 + 2 * DAY + 10 * HOUR, "+85200000003", "Hid", hidden=True)
    await _say(engine, "g1", DAY0 + 2 * DAY + 11 * HOUR, "nora-self", "Nora", nora=True)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit="", key_kind="messages", key_value=str(revoked)))
    await _say(engine, "g2", DAY0 + DAY + 12 * HOUR, "+85200000004", "Cy")
    await SqlRoomRosterStore(engine).record(
        platform="discord", conversation_id="g2", observed_at=DAY0 + DAY + 18 * HOUR,
        roster=Roster(available=True, members=(frozenset({"+85200000004"}),)))
    await _say(engine, "g2", DAY0 + 2 * DAY, "+85200000005", "Late")
    await _say(engine, "g3", DAY0, "+85200000007", "Old")
    await SqlRoomRosterStore(engine).record(
        platform="discord", conversation_id="g3", observed_at=DAY0 + 100 * DAY,
        roster=Roster(available=True, members=()))
    return await rebuild(engine)


async def test_each_change_of_speakers_or_names_is_one_rebuilt_row(engine, seeded) -> None:
    rows = await _rows(engine, "g1")
    assert [(r.observed_at, r.members, r.member_names) for r in rows] == [
        (DAY0 + 10 * HOUR, [["+85200000001"]], {"+85200000001": ["Ana"]}),
        (DAY0 + 11 * HOUR, [["+85200000001"], ["+85200000002"]],
         {"+85200000001": ["Ana"], "+85200000002": ["Bo"]}),
        (DAY0 + 2 * DAY + 9 * HOUR, [["+85200000001", "aci-ana"], ["+85200000002"]],
         {"+85200000001": ["Ana R"], "+85200000002": ["Bo"]}),
    ]
    assert all(r.rebuilt and r.status == "ok" and r.recorded_at == r.observed_at for r in rows)


async def test_rebuilt_rows_end_before_the_first_live_row_and_leave_it(engine, seeded) -> None:
    rows = await _rows(engine, "g2")
    assert [(r.observed_at, r.rebuilt) for r in rows] == [
        (DAY0 + DAY + 12 * HOUR, True), (DAY0 + DAY + 18 * HOUR, False)]
    assert rows[1].members == [["+85200000004"]]


async def test_a_room_everyone_has_left_is_unreadable_not_empty(engine, seeded) -> None:
    rows = [r for r in await _rows(engine, "g3") if r.rebuilt]
    left = datetime.fromtimestamp((_ms(DAY0) + WINDOW_MS + 1) / 1000, UTC)
    assert [(r.observed_at, r.status, r.members) for r in rows] == [
        (DAY0, "ok", [["+85200000007"]]), (left, "unreadable", None)]


async def test_a_second_run_writes_nothing(engine, seeded) -> None:
    assert seeded == 6
    assert await rebuild(engine) == 0


async def test_a_past_cut_keeps_earlier_rebuilt_rows_and_drops_later_ones(engine, seeded) -> None:
    async with engine.connect() as conn:
        images = [image async for part in append_only_as_of(conn, "room_roster", DAY0 + DAY)
                  for image in part]
    assert sorted((i["conversation_id"], datetime.fromisoformat(i["observed_at"]))
                  for i in images) == [
        ("g1", DAY0 + 10 * HOUR), ("g1", DAY0 + 11 * HOUR), ("g3", DAY0)]


@pytest.mark.parametrize("name", ["nora_e6_ready_copy", "generated_eval"])
def test_an_eval_database_is_accepted(name) -> None:
    require_eval_database(f"postgresql+asyncpg://u@h/{name}")


async def test_any_other_database_is_refused_before_it_is_opened(engine, clean_pg_url) -> None:
    with pytest.raises(SystemExit, match="refusing"):
        await main(clean_pg_url)
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(ROOM_ROSTER)) == 0


async def test_a_platform_without_live_names_is_rebuilt_without_names(engine, seeded) -> None:
    await _say(engine, "g4", DAY0, "+85200000008", "Sig", platform="signal")
    assert await rebuild(engine) == 1
    rows = await _rows(engine, "g4")
    assert [(r.members, r.member_names) for r in rows] == [([["+85200000008"]], None)]
