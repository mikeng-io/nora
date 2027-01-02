"""Canonical SQL versions retain effects absent from the final active view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.adoption import backfill
from nora.domain.models import PersonRef
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import BRIDGE_ACTION, MESSAGES
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.subject import sandbox_as_of
from nora.subject.effects import effect_boundary, prepare_effect_reads, read_effects
from nora.subject.environment import IsolatedServices
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

NOW = 2_000_000_000_000


async def effects(engine, boundary, events=()):
    return await read_effects(engine, since=boundary, unit="generated-unit",
        rooms=(("signal", "generated-room"),), people=(), events=list(events))


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_effects_omit_a_forgotten_delivery(scenario, clean_pg_url, pg_template, mode):
    sentinel = "Generated delivery content to forget."
    control = "Unrelated generated delivery content."
    boundary = await effect_boundary(scenario.engine)
    await scenario.item("forgotten-delivery", sentinel, is_nora=1, delivery_status="sent")
    await scenario.item("retained-delivery", control, is_nora=1, delivery_status="sent")
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.graph_id == "forgotten-delivery", MESSAGES.c.unit == UNIT,
        ))
        await conn.execute(sa.insert(BRIDGE_ACTION).values(
            action_id="receipt-of-forgotten-delivery", platform="signal", account_key="fixture",
            owner_kind="live_invocation", owner_id="fixture", op="send",
            request={"target": {"id": ROOM}, "body": sentinel}, request_hash="synthetic",
            state="confirmed", message_id=native,
        ))
    cut = await scenario.now()

    async def evidence(url):
        engine = serve_every_unit(create_sql_engine(url))
        try:
            return await read_effects(
                engine, since=boundary, unit=UNIT,
                rooms=(("signal", ROOM),), people=(), events=[],
            )
        finally:
            await engine.dispose()

    before = str(await evidence(clean_pg_url))
    assert sentinel in before and control in before
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG).forget(
        unit=UNIT, author=PERSON, targets=("forgotten-delivery",), at=AT,
    )
    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            after = str(await evidence(url))
    else:
        after = str(await evidence(clean_pg_url))
    assert sentinel not in after and control in after


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_journey_startup_does_not_adopt_forgotten_messages(
    scenario, clean_pg_url, pg_template, mode,
):
    keys = ("forgotten-adoption", "retained-adoption")
    for key in keys:
        await scenario.item(key)
    account = "generated-adoption-account"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id.in_(keys)).values(
            sender_id=account, person_id=None,
        ))
    cut = await scenario.now()
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG).forget(
        unit=UNIT, author=PERSON, targets=(keys[0],), at=AT,
    )

    async def adopt(engine):
        person = PersonRef("fixture-adoption-person", "Generated Stranger")
        persons = Persons({person.person_id: person}, {("signal", account): person.person_id})
        counts = await backfill(record_store=SqlRecordStore(engine),
                                access=IdentityAccess.for_files(persons, None),
                                metrics=Metrics(), start_delay_seconds=0)
        assert (counts.scanned, counts.marked) == (1, 1)
        async with engine.connect() as conn:
            rows = await conn.execute(sa.select(MESSAGES.c.graph_id, MESSAGES.c.person_id).where(
                MESSAGES.c.graph_id.in_(keys),
            ))
            assert dict(rows.all()) == {keys[0]: None, keys[1]: person.person_id}

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            restored = serve_every_unit(create_sql_engine(url))
            try:
                await adopt(restored)
            finally:
                await restored.dispose()
    else:
        await adopt(scenario.engine)


async def test_versions_survive_change_and_deletion(scenario):
    boundary = await effect_boundary(scenario.engine)
    await scenario.item("changed-and-gone", "First words.")
    row = MESSAGES.c.graph_id == "changed-and-gone"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(row).values(body="Second words."))
        await conn.execute(sa.delete(MESSAGES).where(row))
    result = await read_effects(
        scenario.engine, since=boundary, unit=UNIT, rooms=(("signal", ROOM),), people=(), events=[])
    assert [(item["operation"], item["row"]["image"]["body"]) for item in result["items"]] == [
        ("insert", "First words."), ("update", "Second words."), ("delete", "Second words.")]


@pytest.mark.asyncio
async def test_refused_tool_effects_keep_domain_and_transport_outcomes_separate(clean_pg_url):
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        boundary = await effect_boundary(engine)
        events = [{"kind": "tool_finished", "event_id": "e1", "invocation_id": "i1",
                   "attempt_id": "a1", "tool": {"name": "memo_create", "input": {}},
                   "result": {"status": "success", "content": [{"json": {
                       "status": "refused", "reason": "generated-grounding-absent"}}]}}]
        result = await effects(engine, boundary, events)
        assert result["items"] == []
        [refused] = result["tools"]
        assert refused["ref"] == "tool:e1"
        assert refused["transport_status"] == "success"
        assert refused["outcome"] == {
            "status": "refused", "reason": "generated-grounding-absent"}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_effect_indexes_refuse_an_unowned_or_closed_database(clean_pg_url):
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    foreign = create_sql_engine(
        engine.url.set(database="another-generated-database").render_as_string(hide_password=False))
    try:
        async with IsolatedServices(database_url=clean_pg_url, applications={}) as environment:
            with pytest.raises(ValueError, match="active case-owned database"):
                await prepare_effect_reads(foreign, environment)
            await prepare_effect_reads(engine, environment)
        with pytest.raises(ValueError, match="active case-owned database"):
            await prepare_effect_reads(engine, environment)
    finally:
        await engine.dispose()
        await foreign.dispose()


@pytest.mark.asyncio
async def test_a_prior_delivery_action_completed_inside_the_boundary_is_retained(clean_pg_url):
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(BRIDGE_ACTION).values(action_id="generated-prior-action",
                platform="signal", account_key="generated-account", owner_kind="live_invocation",
                owner_id="generated-invocation", op="send", request={"target": {
                    "id": "generated-room"}}, request_hash="generated-digest",
                created_at=datetime(2000, 1, 1, tzinfo=UTC)))
        boundary = await effect_boundary(engine)
        async with engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_ACTION).values(state="confirmed",
                completed_at=sa.func.clock_timestamp(), platform_ref="generated-native-ref",
                platform_ms=NOW).where(BRIDGE_ACTION.c.action_id == "generated-prior-action"))
        result = await effects(engine, boundary)
        receipts = [row for row in result["items"] if row["kind"] == "delivery"]
        assert len(receipts) == 1, "the completed prior action is missing from the effect cut"
        receipt = receipts[0]
        assert receipt["source"] == "bridge_action"
        assert receipt["row"]["state"] == "confirmed"
        assert receipt["row"]["platform_ref"] == "generated-native-ref"
        assert receipt["row"]["platform_ms"] == NOW
        assert datetime.fromisoformat(receipt["at"]) == datetime.fromisoformat(
            receipt["row"]["completed_at"])
    finally:
        await engine.dispose()


def _action(key: str, **stamps) -> sa.Insert:
    return sa.insert(BRIDGE_ACTION).values(
        action_id=key, platform="signal", account_key="generated-account",
        owner_kind="live_invocation", owner_id="generated-owner", op="send",
        request={"target": {"id": "generated-room"}}, request_hash=f"digest of {key}", **stamps)


@pytest.mark.asyncio
@pytest.mark.parametrize("replay", [False, True], ids=["live", "replay"])
async def test_receipts_that_stood_before_are_no_effects_though_stamped_later(clean_pg_url, replay):
    """A copy's receipts can carry a time after the boundary; only one that changed counts."""
    since = datetime(2026, 9, 26, tzinfo=UTC) if replay else datetime.now(UTC)
    later = since + timedelta(days=2)
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(_action("untouched", state="confirmed", created_at=later,
                                       started_at=later, completed_at=later))
            await conn.execute(_action("updated", state="prepared", created_at=later))
        boundary = await effect_boundary(engine, at=since if replay else None)
        during = since + timedelta(hours=15) if replay else sa.func.clock_timestamp()
        async with engine.begin() as conn:
            await conn.execute(_action("new", state="confirmed", started_at=during,
                                       completed_at=during))
            await conn.execute(sa.update(BRIDGE_ACTION).values(
                state="confirmed", completed_at=during,
            ).where(BRIDGE_ACTION.c.action_id == "updated"))
        result = await effects(engine, boundary)
        assert {row["key"]["action_id"] for row in result["items"]} == {"new", "updated"}
    finally:
        await engine.dispose()
