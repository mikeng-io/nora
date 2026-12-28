"""Every direct line records, when it is written, the person who holds its address: the person's
own line and Nora's every send, never a group line. An unknown or unreadable holder leaves the
line stored, unowned and counted. A private message from outside is not stored. Placeholders."""

from __future__ import annotations

import logging

import pytest
import sqlalchemy as sa

from nora.app.composition_stores import build_record_store
from nora.doctrine.loader import Doctrine
from nora.domain.audience import ONE_TIME_CODE, PROACTIVE, TAG
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.engagement.stages import deliver
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.ingest.pipeline import IngestPipeline
from nora.ingest.policy import TriggerTextPolicy
from nora.obs.metrics import Metrics
from nora.testing.fakes import FakeAdapter
from tests.infra.test_direct_transcript import (
    ADA_LID,
    ADA_SIGNAL,
    ADA_WA,
    GROUP,
    record_store,
    say,
)
from tests.infra.test_direct_transcript import engine as engine
from tests.infra.test_direct_transcript import world as world
from tests.infra.test_proactive_claims import seed_due
from tests.infra.test_proactive_pass import _SEND, ScriptedRunner, setup
from tests.infra.test_retrieval_scope import DM, OTHER
from tests.infra.test_retrieval_scope import scenario as scenario

T0 = 1_790_000_000_000
NOBODY = ("signal", "+85299999999")


async def _owner(engine, row_id: int) -> str | None:
    async with engine.connect() as conn:
        return (await conn.execute(
            sa.select(MESSAGES.c.direct_owner).where(MESSAGES.c.id == row_id))).scalar_one()


async def _only_row(engine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(MESSAGES.c.id))).scalar_one()


@pytest.mark.parametrize("durable", [False, True], ids=["inline", "bridge-queue"])
async def test_a_private_message_from_a_known_person_leaves_no_line_on_either_ingest_path(
    engine, world, durable,
):
    policy, access = world
    pipeline = IngestPipeline(
        record_store=record_store(engine, world), policy=TriggerTextPolicy("nora.000"),
        allowlist=policy, access=access, metrics=Metrics(), spawn=lambda task: task.close(),
    )

    result = await pipeline.run(message=NormalizedMessage(
        *ADA_SIGNAL, "dm", ADA_SIGNAL[1], "Ada", T0, "hello", {},
    ), durable=durable)

    assert result.outcome == "scope_refused"
    async with engine.connect() as conn:
        assert (await conn.execute(sa.select(MESSAGES.c.id))).all() == []


def _doctrine() -> Doctrine:
    return Doctrine(sections=(), text="<nora_doctrine>d</nora_doctrine>", doctrine_text="d",
                    sha256="d" * 8, runtime_context="", loaded_at=0.0)


@pytest.mark.parametrize("audience", [TAG, PROACTIVE, ONE_TIME_CODE],
                         ids=["live-reply", "proactive", "one-time-code"])
async def test_noras_direct_send_records_who_holds_the_address_it_went_to(
    engine, world, audience,
):
    inbound = NormalizedMessage(*ADA_SIGNAL, "dm", ADA_SIGNAL[1], "Ada", T0, "hi", {})
    handle = deliver.build(
        store=record_store(engine, world), adapter=FakeAdapter(), target=inbound.target(),
        doctrine=_doctrine(), canary="CANARY", tag_id="tag-1", nora_sender_id="nora",
        conversation_id=ADA_SIGNAL[1], budgets={"message_send": 1}, terminal=frozenset(),
        metrics=Metrics(), audience=audience, composer=None,
    )

    assert await handle.deliverer.deliver("Generated reply", source=audience) is True

    assert await _owner(engine, await _only_row(engine)) == "p1"


async def test_a_proactive_message_records_who_holds_its_direct_address(scenario):
    await seed_due(scenario, origin_room=None, owed_to=OTHER)
    poller, sender, _ = setup(scenario, ScriptedRunner((_SEND,)))

    await poller.poll()

    async with scenario.engine.connect() as conn:
        owners = (await conn.execute(sa.select(MESSAGES.c.direct_owner).where(
            MESSAGES.c.is_nora == 1, MESSAGES.c.conversation_id == DM))).scalars().all()
    assert sender.sent and owners == [OTHER]


async def test_whatsapp_phone_and_lid_forms_record_the_same_owner(engine, world):
    store = record_store(engine, world)

    by_phone = await say(store, ADA_WA, person="p1", ts=T0, body="phone form")
    by_lid = await say(store, ADA_LID, person="p1", ts=T0 + 1, body="lid form")
    noras = await say(store, ADA_LID, person=None, ts=T0 + 2, body="reply", nora=True)

    assert [await _owner(engine, i) for i in (by_phone, by_lid, noras)] == ["p1"] * 3


async def test_a_group_line_records_no_owner_and_is_not_counted_unowned(engine, world):
    metrics = Metrics()
    row_id = await say(record_store(engine, world, metrics=metrics), GROUP, person="p1", ts=T0,
                       body="hi all", kind="group")

    assert await _owner(engine, row_id) is None
    assert metrics.get("nora_direct_lines_unowned_total", platform="signal",
                       reason="unknown") == 0


@pytest.mark.parametrize("sender", ["p2", None], ids=["another-person", "unresolved"])
async def test_a_line_not_known_to_come_from_the_holder_is_stored_unowned_and_counted(
    engine, world, sender,
):
    metrics = Metrics()

    row_id = await say(record_store(engine, world, metrics=metrics), ADA_SIGNAL, person=sender,
                       ts=T0, body="not ada's words", sender="+85290000002")

    assert row_id and await _owner(engine, row_id) is None
    assert metrics.get("nora_direct_lines_unowned_total", platform="signal",
                       reason="other_sender") == 1


@pytest.mark.parametrize("reason", ["unknown", "unavailable"])
async def test_a_line_whose_holder_cannot_be_named_is_stored_unowned_counted_and_not_logged(
    engine, world, caplog, reason,
):
    async def _down(_platform: str, _address: str) -> str | None:
        raise ConnectionError("identity store down")

    metrics = Metrics()
    room = NOBODY if reason == "unknown" else ADA_SIGNAL
    store = record_store(engine, world, metrics=metrics,
                         resolver=_down if reason == "unavailable" else None)
    caplog.set_level(logging.DEBUG)

    row_id = await say(store, room, person=None, ts=T0, body="kept", nora=True,
                       status=DeliveryStatus.PENDING)

    assert row_id and await _owner(engine, row_id) is None
    assert metrics.get("nora_direct_lines_unowned_total", platform="signal", reason=reason) == 1
    assert not [r for r in caplog.records if r.name.startswith("nora.infra.sql")]


async def test_the_composed_record_store_records_owners(engine, world, example_config):
    record_store = build_record_store(
        example_config, engine, Metrics(), self_ids=lambda _: frozenset(),
        access=world[1]).record_store
    assert isinstance(record_store, SqlRecordStore)

    row_id = await say(record_store, ADA_SIGNAL, person="p1", ts=T0, body="hello")

    assert await _owner(engine, row_id) == "p1"
