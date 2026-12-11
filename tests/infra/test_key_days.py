"""The reflection key's days: each active day's inputs as the replay reads them at its end."""

import hashlib
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import room_key
from nora.domain.media import MediaBlob
from nora.domain.models import NormalizedMessage
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import MEDIA_ITEM, REGISTRY
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.memory import wire
from tests.infra.test_media_item_search import _Revisions
from tests.infra.test_media_reading_at_clock import _reading_history
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

DAY1, DAY2, DAY3 = (datetime(2026, 11, day, tzinfo=UTC) for day in (1, 2, 3))
HOUR = timedelta(hours=1)


async def _visual(scenario, name: str, at: datetime) -> str:
    """A carried image taken at `at`; its media item's graph id."""
    sha256 = hashlib.sha256(name.encode()).hexdigest()
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons), _Revisions())
    message = NormalizedMessage(
        "signal", ROOM, "group", "fixture-sender", None, int(at.timestamp() * 1000), "", {},
        media_blobs=(MediaBlob(sha256, "image/png", 8, "generated.png"),))
    await SqlRecordStore(scenario.engine, registration=registration).append(
        message=message, person_id=PERSON)
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id).where(
            MEDIA_ITEM.c.sha256 == sha256))


async def _revoke(scenario, graph_id: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="forget", unit=UNIT, kind="item", table_name="forget_request"))
        await conn.execute(sa.text(
            "INSERT INTO forget_request (author, targets, delete_now, graph_id, unit) "
            "VALUES ('fixture', ARRAY[:target], false, 'forget', :unit)"),
            {"target": graph_id, "unit": UNIT})


async def test_key_days_reads_at_each_days_end(scenario):
    await scenario.item("d1-early", "Ann is moving to Tokyo", at=AT)
    await scenario.item("d1-late", "Bob replies", at=DAY2 - timedelta(minutes=30))
    await scenario.item("d1-revoked", "Taken back", at=AT + HOUR)
    await scenario.item("d2-first", "Ann packs", at=DAY2 + timedelta(minutes=5))
    seen = await _visual(scenario, "seen", AT)
    unread = await _visual(scenario, "unread", AT)
    later = await _visual(scenario, "later", DAY2 + 10 * HOUR)
    for name, at, title in (("seen", AT + 6 * HOUR, "Ramen bowl"),
                            ("unread", DAY2 + HOUR, "Night market"),
                            ("later", DAY2 + 11 * HOUR, "Shibuya map")):
        await _reading_history(
            scenario.engine, hashlib.sha256(name.encode()).hexdigest(), [("insert", at, title)])
    await _revoke(scenario, "d1-revoked")
    await bootstrap_ready(scenario.engine)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    reader = wire.key_days(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        scenario.policy)

    days = await reader.days(UNIT, room_key("signal", ROOM), DAY1, DAY3 + 12 * HOUR)

    # day 3 holds nothing; the other two are active
    assert [d["day"] for d in days] == ["2026-11-01", "2026-11-02"]
    first, second = ({r["id"]: r for r in d["rows"]} for d in days)
    # a message after a day's end is not in that day, and a revoked row is in none
    assert {"d1-early", "d1-late"} <= set(first) and "d2-first" not in first
    assert "d2-first" in second and "d1-late" not in second
    assert "d1-revoked" not in first and "d1-revoked" not in second
    assert "Tokyo" in first["d1-early"]["text"] and first["d1-early"]["persons"] == [PERSON]
    # a reading shows only if it was available by that day's end; the ids are the graph ids
    assert "Ramen bowl" in first[seen]["text"] and first[seen]["media"] is True
    assert "Night market" not in first[unread]["text"] and first[unread]["media"] is True
    assert "Shibuya map" in second[later]["text"]
    assert days[0]["ends_at"] == (DAY2 - timedelta(microseconds=1)).isoformat()
