"""Read the stored support tally through the graph's ordinary scoped read."""

# ruff: noqa: F811 - pytest resolves the imported scenario fixture.

from datetime import timedelta

import sqlalchemy as sa

from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import CLAIM_SUPPORT, MEDIA_ITEM
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.schema import MESSAGES
from nora.memory.domain.retrieval import RetrievedSupport
from nora.memory.wire import claim_support, memory_intake
from tests.infra.test_graph_propose import BASIS, claim_payload, propose, wake_scope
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
    assert await claim_support(scenario.engine).rebuild(unit=UNIT, claim_id="trait", at=later) == 2
    trait = (await _read(scenario, "trait"))["trait"]
    assert trait.part == "trait"
    assert trait.support == RetrievedSupport(2, later)


async def test_missing_tally_is_unknown(scenario) -> None:
    await scenario.claim("fact")
    fact = (await _read(scenario, "fact"))["fact"]
    assert fact.part == "fact"
    assert fact.support is None


async def test_photo_and_trip_count_as_separate_nights_and_same_night_photos_count_once(scenario):
    overnight = AT + timedelta(hours=5)
    later = AT + timedelta(days=2)
    async with scenario.engine.begin() as conn:
        for key, at in (("first-photo", AT), ("overnight-photo", overnight)):
            message = await visual_message(conn, key, at=at, stimulus=None)
            await write_media_items(conn, message, (blob(key),))
        first, second = await conn.scalars(sa.select(
            MEDIA_ITEM.c.graph_id,
        ).order_by(MEDIA_ITEM.c.occurred_at))
    build = await _gathering_build(scenario)
    trip = await _trip(scenario, build, "night-three-trip", later, later + timedelta(minutes=10))
    with wake_scope(first, second, trip):
        result = await propose(scenario, [
            claim_payload(part="trait", citations=[first, second]),
            claim_payload(part="trait", citations=[first, trip]),
        ])
    same_night, separate_nights = result["operations"]
    assert same_night["status"] == separate_nights["status"] == "admitted", result
    assert await _stored_support(scenario, same_night["id"]) == (1, overnight)
    assert await _stored_support(scenario, separate_nights["id"]) == (2, later)

    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    await memory_intake(scenario.engine, registration).forget(
        unit=UNIT, author=PERSON, targets=(trip,), at=later + timedelta(minutes=20),
    )
    assert await _stored_support(scenario, separate_nights["id"]) == (1, AT)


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

    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    record = SqlRecordStore(
        scenario.engine, registration=registration, claim_support=claim_support(scenario.engine),
    )
    async with scenario.engine.connect() as conn:
        message_id = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == message,
        ))
    assert await record.hide_message(message_id=message_id, now_ms=int(AT.timestamp() * 1000))
    assert (await _read(scenario, admitted["id"]))[admitted["id"]].support is None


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
    support = claim_support(scenario.engine)
    assert await support.rebuild(unit=UNIT, claim_id="trait", at=AT) == 1
    assert (await _read(scenario, "trait"))["trait"].support == RetrievedSupport(1, AT)

    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    await memory_intake(scenario.engine, registration).forget(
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
