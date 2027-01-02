"""Read the stored support tally through the graph's ordinary scoped read."""

# ruff: noqa: F811 - pytest resolves the imported scenario fixture.

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM_SUPPORT, MEDIA_ITEM, REGISTRY
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGE_REACTION, MESSAGES
from nora.memory.domain.retrieval import RetrievedSupport
from nora.memory.wire import claim_support, memory_intake
from tests.builders import HONG_KONG
from tests.infra.test_graph_propose import BASIS, claim_payload, propose, wake_scope
from tests.infra.test_item_registration import _registration
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    PERSON,
    READ,
    UNIT,
    references,
    scenario,  # noqa: F401
    write_edge,
)
from tests.infra.test_wake_gatherings import _gathering_build, _trip


async def _read(scenario, *keys):
    result = await scenario.service().retrieve(READ, references(*keys), BOUNDS)
    assert result.status == "ok"
    return {row.graph_id: row for row in result.rows}


async def _stored_support(scenario, claim_id):
    async with scenario.engine.connect() as conn:
        support = CLAIM_SUPPORT.c
        return (await conn.execute(sa.select(
            support.support_count, support.last_evidenced_at,
        ).where(support.unit == UNIT, support.claim_id == claim_id))).one_or_none()


async def test_retrieves_the_tally_and_last_evidenced_time(scenario) -> None:
    later = AT + timedelta(days=1)
    await scenario.item("first", body="Generated first occasion")
    await scenario.item("second", body="Generated second occasion", at=later)
    await scenario.claim("trait", part="trait")
    await write_edge(scenario, "trait", "first", "cites")
    await write_edge(scenario, "trait", "second", "cites")
    assert await claim_support(scenario.engine,
                               zone=HONG_KONG).rebuild(unit=UNIT, claim_id="trait", at=later) == 2
    trait = (await _read(scenario, "trait"))["trait"]
    assert trait.part == "trait"
    assert trait.support == RetrievedSupport(2, later)


async def test_missing_tally_is_unknown(scenario) -> None:
    await scenario.claim("fact")
    fact = (await _read(scenario, "fact"))["fact"]
    assert fact.part == "fact"
    assert fact.support is None


async def test_a_trait_counts_a_photo_and_a_trip_then_drops_the_revoked_trip(scenario):
    later = AT + timedelta(days=2)
    async with scenario.engine.begin() as conn:
        message = await visual_message(conn, "first-photo", at=AT, stimulus=None)
        await write_media_items(conn, message, (blob("first-photo"),))
        photo = await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id))
    build = await _gathering_build(scenario)
    trip = await _trip(scenario, build, "night-three-trip", later, later + timedelta(minutes=10))
    with wake_scope(photo, trip):
        result = await propose(scenario, [claim_payload(part="trait", citations=[photo, trip])])
    [trait] = result["operations"]
    assert trait["status"] == "admitted", result
    assert await _stored_support(scenario, trait["id"]) == (2, later)

    await memory_intake(scenario.engine, _registration(), zone=HONG_KONG).forget(
        unit=UNIT, author=PERSON, targets=(trip,), at=later + timedelta(minutes=20),
    )
    assert await _stored_support(scenario, trait["id"]) == (1, AT)


async def test_exchange_citation_counts_as_support_then_loses_its_revoked_message(scenario):
    message = await scenario.exchange("generated-evidence-exchange")
    with wake_scope("generated-evidence-exchange"):
        result = await propose(scenario, [
            claim_payload(part="trait", citations=["generated-evidence-exchange"]),
        ])
    [admitted] = result["operations"]
    assert admitted["status"] == "admitted", result
    rows = await _read(scenario, admitted["id"])
    assert rows[admitted["id"]].support == RetrievedSupport(1, AT)

    record = SqlRecordStore(
        scenario.engine, registration=_registration(),
        on_evidence_revoked=claim_support(scenario.engine, zone=HONG_KONG).rebuild_revoked,
    )
    async with scenario.engine.connect() as conn:
        message_id = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == message,
        ))
    assert await record.hide_message(message_id=message_id, now_ms=int(AT.timestamp() * 1000))
    assert (await _read(scenario, admitted["id"]))[admitted["id"]].support is None


_TOUCHES = {
    "message_edit": (MESSAGE_EDIT, {"body": "Generated correction"}),
    "message_reaction": (MESSAGE_REACTION, {"sender_id": "generated", "emoji": "+1"}),
    "message_delete": (MESSAGE_DELETE, {"sender_id": "generated"}),
}


@pytest.mark.parametrize("touch", sorted(_TOUCHES))
@pytest.mark.parametrize("how", ["hidden", "forgotten", "forgotten-and-deleted"])
async def test_a_touch_stops_counting_when_its_message_is_withdrawn(scenario, touch, how):
    later = AT + timedelta(days=1)
    await scenario.item("touched-message")
    await scenario.item("other-evidence", at=later)
    table, values = _TOUCHES[touch]
    async with scenario.engine.begin() as conn:
        message_id = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == "touched-message",
        ))
        await conn.execute(sa.insert(REGISTRY).values(
            id="generated-touch", unit=UNIT, kind="item", table_name=touch,
        ))
        await conn.execute(sa.insert(table).values(
            message_id=message_id, ts=int(AT.timestamp() * 1000), unit=UNIT,
            graph_id="generated-touch", occurred_at=AT, asserted_at=AT, writer="SqlRecordStore",
            **values,
        ))
    await scenario.claim("trait", part="trait")
    await write_edge(scenario, "trait", "generated-touch", "cites")
    await write_edge(scenario, "trait", "other-evidence", "cites")
    support = claim_support(scenario.engine, zone=HONG_KONG)
    assert await support.rebuild(unit=UNIT, claim_id="trait", at=later) == 2

    if how == "hidden":
        record = SqlRecordStore(
            scenario.engine, registration=_registration(),
            on_evidence_revoked=support.rebuild_revoked,
        )
        assert await record.hide_message(
            message_id=message_id, now_ms=int(later.timestamp() * 1000),
        )
    else:
        result = await memory_intake(scenario.engine, _registration(), zone=HONG_KONG).forget(
            unit=UNIT, author="generated-person", targets=["touched-message"], at=later,
            delete_now=how == "forgotten-and-deleted",
        )
        if how == "forgotten-and-deleted":
            assert (result.tombstoned, result.blocked) == (("touched-message",), ())
    assert await _stored_support(scenario, "trait") == (1, later)


async def test_claim_support_follows_added_citations_and_claim_revisions(scenario):
    later = AT + timedelta(days=1)
    await scenario.item("observed-source")
    await scenario.item("later-observation", at=later)
    with wake_scope("observed-source", "later-observation"):
        result = await propose(scenario, [claim_payload(part="trait")])
        [created] = result["operations"]
        assert created["status"] == "admitted", result
        assert await _stored_support(scenario, created["id"]) == (1, AT)
        result = await propose(scenario, [{
            "op": "add_edge", "type": "cites", "source": created["id"],
            "target": "later-observation", "citations": [], **BASIS,
        }])
        assert result["operations"][0]["status"] == "admitted", result
        assert await _stored_support(scenario, created["id"]) == (2, later)
        result = await propose(scenario, [claim_payload(
            op="revise", part="trait", base=created["id"], citations=["later-observation"],
        )])
        [revised] = result["operations"]
        assert revised["status"] == "admitted", result
        assert await _stored_support(scenario, revised["id"]) == (1, later)


async def test_rebuilt_tally_of_only_hidden_item_is_unknown(scenario) -> None:
    await scenario.claim("trait", part="trait")
    await scenario.item("evidence")
    await write_edge(scenario, "trait", "evidence", "cites")
    support = claim_support(scenario.engine, zone=HONG_KONG)
    assert await support.rebuild(unit=UNIT, claim_id="trait", at=AT) == 1
    assert (await _read(scenario, "trait"))["trait"].support == RetrievedSupport(1, AT)

    await memory_intake(scenario.engine, _registration(), zone=HONG_KONG).forget(
        unit=UNIT, author=PERSON, targets=("evidence",), at=AT,
    )
    rows = await _read(scenario, "trait")
    assert "evidence" not in rows
    assert rows["trait"].support is None


async def test_item_has_no_claim_part_or_support(scenario) -> None:
    await scenario.item("item")
    item = (await _read(scenario, "item"))["item"]
    assert item.kind == "item"
    assert (item.part, item.support) == (None, None)


async def test_only_pointer_entity_has_pointer_kind(scenario) -> None:
    await scenario.entity("person", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.entity("topic")
    rows = await _read(scenario, "person", "topic")
    assert rows["person"].pointer_kind == "identity"
    assert rows["topic"].pointer_kind is None
