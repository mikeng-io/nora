"""`nora persons recognition-check` over real Postgres: counts of rooms and people, and no more."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.recognition_check import check, render
from nora.domain.ports import Roster
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.room_roster import SqlRoomRosterStore
from nora.infra.sql.schema import MESSAGES
from nora.people import SqlRecognitionChoice
from tests.unit.test_recognition_members import BY_CODE, _access

NOW = datetime(2026, 12, 24, tzinfo=UTC)


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


async def _said(engine: AsyncEngine, room: str, sender: str, *, nora: bool = False) -> None:
    key = f"said:{room}:{sender}"
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=key, unit="friends", kind="item"))
        await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id=room, conversation_type="group", sender_id=sender,
            ts=1, body="hello", is_nora=int(nora), unit="friends", delivery_status="sent",
            graph_id=key, origin_room=f"signal:{room}"))


async def _listed(engine: AsyncEngine, room: str, at: datetime, *accounts: str) -> None:
    await SqlRoomRosterStore(engine).record(
        platform="signal", conversation_id=room, observed_at=at, roster=Roster(
            bool(accounts), tuple(frozenset({account}) for account in accounts)))


async def test_it_counts_the_rooms_with_a_stranger_and_the_members_it_would_include(
    engine: AsyncEngine,
) -> None:
    access, _ = await _access()  # room-0 and room-2 are closed, room-1 is open to anyone.
    for room in ("room-0", "room-1", "room-2"):
        await _said(engine, room, "id-ada")
    await _said(engine, "room-0", "own-account", nora=True)
    await _listed(engine, "room-0", NOW, "id-ada", "own-account", "id-of-nobody")
    choices = SqlRecognitionChoice(engine)
    await choices.turn_off(("bea",), set_by="bea", erasers=())
    await choices.turn_on(("eli",), set_by="eli")

    found = await check(engine, access, BY_CODE)

    assert found.rooms["signal"] == {
        "all": 3, "unregistered account": 1, "open to anyone": 1, "list unread": 1}
    assert found.people == {
        "all": 8, "included": 2, "said no": 1, "said yes": 1, "still asked": 4}
    text = "\n".join(render(found))
    assert "1 hold an unregistered account: no name is told (signal 1)" in text
    assert '2 would be included by members = "included"' in text
    assert not any(secret in text for secret in ("id-", "room-", "friends"))

    await _listed(engine, "room-0", NOW + timedelta(hours=1), "id-ada", "own-account")
    await _listed(engine, "room-2", NOW, "id-far", "id-ada")
    assert (await check(engine, access, BY_CODE)).rooms["signal"] == {
        "all": 3, "everybody known": 2, "open to anyone": 1}


async def test_what_cannot_be_read_is_no_count_of_nobody(engine: AsyncEngine) -> None:
    access, grants = await _access()
    await _said(engine, "room-0", "id-ada")
    grants.down = True
    found = await check(engine, access, BY_CODE)
    assert found.people is None
    assert found.rooms["signal"] == {"all": 1, "access unread": 1}
    assert "nothing is known of who is included" in render(found)[-1]
