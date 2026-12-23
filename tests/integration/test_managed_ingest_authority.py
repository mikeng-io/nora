"""Managed ingest failure reaches the queue boundary without committing a denied handoff."""

import dataclasses
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.bridge_queue import (
    INGEST_NS,
    DbSpeakingLocks,
    StreamReader,
    WorkRunner,
    stream_name,
)
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.media import MediaRef
from nora.domain.models import EditTarget, NormalizedMessage
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.ingest.pipeline import IngestPipeline
from nora.ingest.policy import TriggerTextPolicy
from nora.obs.metrics import Metrics
from nora.people.app.managed_authority import AuthorityService
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.queue import CONSUMER_GROUP, StreamProducer, ensure_group
from nora.platform.bridge.rehydrate import message_to_dict
from nora.platform.registry import MediaSourceRegistry
from nora.policy import Conversation, Policy
from nora.testing import FakeBlobStore, FakeMediaSource
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeIdentityRegistry,
    FakeTopologySource,
)

PERSON = "generated-person"
ACCOUNT = Identifier("signal", "uuid", "generated-account")
ROOM_ID = "generated-room"
ROOM = Scope(ScopeKind.ROOM, f"signal/{ROOM_ID}")
MESSAGE = NormalizedMessage(
    "signal", ROOM_ID, "group", ACCOUNT.value, "Generated person",
    1_790_000_000_000, "nora.000 hello", {},
)
SIBLING = "generated-sibling-person"
SIBLING_ACCOUNT = Identifier("signal", "uuid", "generated-sibling-account")
SIBLING_ROOM = Scope(ScopeKind.ROOM, "signal/generated-sibling-room")
SIBLING_MESSAGE = NormalizedMessage(
    "signal", ROOM_ID, "group", SIBLING_ACCOUNT.value, "Generated sibling person",
    1_790_000_000_000, "nora.000 hello", {},
)


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _pipeline(engine):
    bindings = SqlBindingStore(engine)
    statements = SqlStatementRecord(engine)
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={ROOM.id: ("generated-unit", False),
               SIBLING_ROOM.id: ("generated-sibling-unit", False)},
        units={"generated-unit": "generated-workspace",
               "generated-sibling-unit": "generated-workspace"},
        workspaces={"generated-workspace"},
    )
    for person, account, member_scope in (
            (PERSON, ACCOUNT, ROOM), (SIBLING, SIBLING_ACCOUNT, SIBLING_ROOM)):
        assert (await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                str(uuid4()), person, "signal", frozenset({account}), AccountState.BOUND
            ), membership=None,
        )).status is OutcomeStatus.COMPLETE
        addr = await topology.address_of(member_scope)
        assert addr is not None
        assert (await statements.change(
            add=(
                Statement(Identity(person), Action.SPEAK, addr, Effect.ALLOW, authored()),
                Statement(Identity(person), Action.VIEW, addr, Effect.ALLOW, authored()),
            ),
            operation_id=f"seed-{person}",
        )).status is OutcomeStatus.COMPLETE
    authority = AuthorityService(bindings, statements, grants, topology)
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    access = IdentityAccess(
        bindings=bindings, authority=authority,
        topology=topology, registry=FakeIdentityRegistry(),
    )
    room = Conversation("signal", frozenset({ROOM_ID}), frozenset(), unit="generated-unit")
    policy = Policy((room,), _by_id={("signal", ROOM_ID): room})
    pipeline = IngestPipeline(
        audit=SqlRecordStore(engine),
        policy=TriggerTextPolicy("nora.000"),
        allowlist=policy, access=access, metrics=Metrics(), spawn=lambda task: task.close(),
    )
    return pipeline, grants, statements, authority, topology


async def _message_count(engine):
    async with engine.connect() as conn:
        return (await conn.execute(sa.text("SELECT count(*) FROM messages"))).scalar_one()


async def test_durable_authority_outage_leaves_no_committed_handoff_and_recovers_once(engine):
    pipeline, backend, _, _, _ = await _pipeline(engine)
    handoffs = []

    async def handoff(_conn, row_id, context):
        handoffs.append((row_id, context["decision"]))

    backend.down = True
    pending = await pipeline.run(message=MESSAGE, tx_hook=handoff, durable=True)
    assert pending.outcome == "sender_unavailable"
    assert await _message_count(engine) == 0
    assert handoffs == []

    backend.down = False
    recovered = await pipeline.run(message=MESSAGE, tx_hook=handoff, durable=True)
    assert recovered.outcome == "engaged"
    assert recovered.person.person_id == PERSON
    assert await _message_count(engine) == 1
    assert len(handoffs) == 1 and handoffs[0][1].engage


async def test_inline_authority_outage_is_unavailable_instead_of_recorded_silence(engine):
    pipeline, backend, _, _, _ = await _pipeline(engine)
    backend.down = True
    result = await pipeline.run(message=MESSAGE)
    assert result.outcome == "sender_unavailable"
    assert result.decision.reason == "sender_unavailable"
    assert not result.decision.engage
    assert await _message_count(engine) == 1


async def test_a_member_only_of_a_sibling_unit_is_refused_at_the_same_entry(engine):
    """Admitted in the sibling unit's room, nothing here: `member` confers
    on its own Room scope alone, so the sender bound to a real sibling-unit
    membership is refused at the same ingest entry that admits this room's
    member — and no handoff commits."""
    pipeline, _, _, _, _ = await _pipeline(engine)
    handoffs = []

    async def handoff(_conn, row_id, context):
        handoffs.append((row_id, context["decision"]))

    refused = await pipeline.run(message=SIBLING_MESSAGE, tx_hook=handoff, durable=True)
    assert not refused.decision.engage
    assert refused.decision.reason == "sender_not_allowed"
    assert [decision.engage for _, decision in handoffs] == [False]

    admitted = await pipeline.run(message=MESSAGE, tx_hook=handoff, durable=True)
    assert admitted.decision.engage
    assert admitted.person.person_id == PERSON
    assert [decision.engage for _, decision in handoffs] == [False, True]


def _bridge_envelope(body: str, ts: int) -> Envelope:
    account_key = "+00000000001"
    msg = NormalizedMessage(
        "signal", ROOM_ID, "group", ACCOUNT.value, "Generated person",
        ts, body, {"dataMessage": {"message": body}}, message_id=f"m-{ts}",
    )
    sk = canonical_source_key("signal", account_key, ROOM_ID, "message", str(ts))
    return Envelope(
        platform="signal", account_key=account_key, kind="message",
        source_key=sk, event_id=event_id(sk, key=b"test-correlation-key", key_version=1),
        conversation_id=ROOM_ID, conversation_type="group",
        sender_id=ACCOUNT.value, sender_name="Generated person", sent_ms=ts,
        received_ms=ts + 1, queued_ms=ts + 2, time_quality="upstream",
        message=message_to_dict(msg), receipt=None, admission_rev=1,
    )


async def _pending_count(redis_client, stream: str) -> int:
    info = await redis_client.xpending(stream, CONSUMER_GROUP)
    return info["pending"] if isinstance(info, dict) else info[0]


async def test_bridge_access_outage_reparks_in_order_without_spending_attempts(
    engine, redis_client,
):
    pipeline, backend, _, _, _ = await _pipeline(engine)
    store = SqlBridgeStore(engine)
    account_key = "+00000000001"
    stream = stream_name("signal", account_key)
    await ensure_group(redis_client, stream)

    env1 = _bridge_envelope("nora.000 first", 1_790_000_001_000)
    env2 = _bridge_envelope("second ambient", 1_790_000_002_000)
    producer = StreamProducer(redis_client, stream)
    sid1, _ = await producer.enqueue(env1)
    sid2, _ = await producer.enqueue(env2)

    reader = StreamReader(
        platform="signal", account_key=account_key, redis=redis_client, store=store,
    )
    # Deliver via xreadgroup so the consumer group owns both entries as pending.
    batch = await redis_client.xreadgroup(
        CONSUMER_GROUP, reader._consumer, {stream: ">"}, count=10,
    )
    for _stream, entries in batch:
        for sid, fields in entries:
            await reader._register(sid, fields)
    assert (sid1, sid2) and await _pending_count(redis_client, stream) == 2

    runner = WorkRunner(
        store=store, redis=redis_client, ingest=pipeline, engagement=None,
        slots=ConversationSlots(maxlen=8, spawn=lambda task: task.close()),
        db_locks=DbSpeakingLocks(store),
        adapters={}, metrics=Metrics(), allowlist=pipeline._allowlist,
    )

    backend.down = True
    delays: list[float] = []
    for _ in range(7):
        work = await store.claim_next(
            owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}),
        )
        assert work is not None and work.event_id == env1.event_id
        await runner._execute(work)

        async with engine.connect() as conn:
            row = (await conn.execute(
                sa.select(
                    BRIDGE_WORK.c.state,
                    BRIDGE_WORK.c.attempts,
                    sa.extract("epoch", BRIDGE_WORK.c.due_at - BRIDGE_WORK.c.updated_at)
                    .label("delay"),
                ).where(BRIDGE_WORK.c.id == work.id)
            )).mappings().one()
        assert row["state"] == "pending"
        assert row["attempts"] == 0
        delays.append(float(row["delay"]))

        # While env1 is parked waiting on the outage, env2 in the same conversation
        # must not overtake it.
        overtake = await store.claim_next(
            owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}),
        )
        assert overtake is None
        assert await _pending_count(redis_client, stream) == 2
        assert await _message_count(engine) == 0

        async with engine.begin() as conn:
            await conn.execute(
                sa.update(BRIDGE_WORK).where(BRIDGE_WORK.c.id == work.id).values(
                    due_at=sa.func.now() - sa.text("interval '1 second'"),
                    created_at=BRIDGE_WORK.c.created_at - sa.text("interval '25 seconds'"),
                )
            )

    assert 1 <= delays[0] < delays[2] < delays[5] <= 60

    # Authority returns: env1 records and acks first, then env2 in order.
    backend.down = False
    work1 = await store.claim_next(
        owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}),
    )
    assert work1 is not None and work1.event_id == env1.event_id
    await runner._execute(work1)
    assert await _pending_count(redis_client, stream) == 1

    work2 = await store.claim_next(
        owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}),
    )
    assert work2 is not None and work2.event_id == env2.event_id
    await runner._execute(work2)
    assert await _pending_count(redis_client, stream) == 0

    async with engine.connect() as conn:
        bodies = list((await conn.execute(
            sa.select(MESSAGES.c.body).order_by(MESSAGES.c.id)
        )).scalars())
    assert bodies == ["nora.000 first", "second ambient"]


async def test_waiting_out_an_outage_fetches_an_attachment_only_once(engine):
    pipeline, backend, _, _, _ = await _pipeline(engine)
    source = FakeMediaSource({"a1": b"generated bytes"})
    pipeline._media_sources = MediaSourceRegistry([source])
    pipeline._blobs = FakeBlobStore()
    photo = dataclasses.replace(
        MESSAGE, media=(MediaRef(platform_id="a1", media_type="image/jpeg"),))

    backend.down = True
    for attempt in range(4):
        held = await pipeline.run(message=photo, durable=True, waited=attempt > 0)
        assert held.outcome == "sender_unavailable"
    assert len(source.fetched) == 1

    backend.down = False
    assert (await pipeline.run(message=photo, durable=True, waited=True)).decision.engage
    assert len(source.fetched) == 2
    assert pipeline._metrics.get("nora_messages_total") == 1


async def test_a_person_blocked_until_a_change_is_confirmed_is_recorded_not_waited_for(engine):
    pipeline, _backend, statements, _, _ = await _pipeline(engine)
    held = next(s for s in await statements.all_statements() if s.subject == Identity(PERSON))
    assert (await statements.change(
        add=(dataclasses.replace(held, effect=Effect.DENY),),
        narrow=(Identity(PERSON),), operation_id="generated-operation",
    )).status is OutcomeStatus.COMPLETE

    result = await pipeline.run(message=MESSAGE, durable=True)
    assert result.outcome == "recorded"
    assert result.decision.reason == "sender_not_allowed"
    assert await _message_count(engine) == 1


async def test_a_busy_conversation_lock_spends_no_attempt(engine, redis_client):
    pipeline, backend, _, _, _ = await _pipeline(engine)
    store = SqlBridgeStore(engine)
    reader = StreamReader(
        platform="signal", account_key="+00000000001", redis=redis_client, store=store,
    )
    await ensure_group(redis_client, reader.stream)
    sid, _ = await StreamProducer(redis_client, reader.stream).enqueue(
        _bridge_envelope("hello", 1_790_000_001_000))
    [(_, fields)] = await redis_client.xrange(reader.stream, sid, sid)
    await reader._register(sid, fields)
    runner = WorkRunner(
        store=store, redis=redis_client, ingest=pipeline, engagement=None,
        slots=ConversationSlots(maxlen=8, spawn=lambda task: task.close()),
        db_locks=DbSpeakingLocks(store),
        adapters={}, metrics=Metrics(), allowlist=pipeline._allowlist,
    )

    async with store.advisory_lock(INGEST_NS, "signal", "+00000000001", ROOM_ID) as held:
        assert held
        for _ in range(6):
            work = await store.claim_next(owner="w-test", kinds=frozenset({"ingest"}))
            assert work is not None
            await runner._execute(work)
            async with engine.begin() as conn:
                await conn.execute(sa.update(BRIDGE_WORK).values(due_at=sa.func.now()))
    async with engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK))).mappings().one()
    assert (row["state"], row["attempts"], row["generation"]) == ("pending", 0, 12)

    # It never waited for access and needs none, so an outage does not hold it now.
    backend.down = True
    work = await store.claim_next(owner="w-test", kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    assert await _message_count(engine) == 1
    assert pipeline._metrics.get("nora_messages_total") == 1


async def test_durable_edit_authority_outage_leaves_edit_unrecorded_until_recovery(engine):
    pipeline, backend, _, _, _ = await _pipeline(engine)
    initial = NormalizedMessage(
        "signal", ROOM_ID, "group", ACCOUNT.value, "Generated person",
        1_790_000_010_000, "hello", {}, message_id="m-orig",
    )
    rec = await pipeline.run(message=initial, durable=True)
    assert rec.outcome == "recorded"

    edit = NormalizedMessage(
        "signal", ROOM_ID, "group", ACCOUNT.value, "Generated person",
        1_790_000_020_000, "nora.000 hello", {}, message_id="m-edit",
        edit_of=EditTarget(sent_ts=1_790_000_010_000),
    )
    backend.down = True
    pending = await pipeline.run(message=edit, durable=True)
    assert pending.outcome == "sender_unavailable"
    assert pending.message is None

    backend.down = False
    recovered = await pipeline.run(message=edit, durable=True)
    assert recovered.outcome == "edit_engaged"
    assert recovered.decision is not None and recovered.decision.engage


async def test_current_revocation_refuses_managed_ingest_after_a_positive_admission(engine):
    pipeline, _grants, statements, authority, topology = await _pipeline(engine)
    admitted = await pipeline.run(message=MESSAGE, durable=True)
    assert admitted.decision.engage
    assert (await statements.change(
        release=(
            Statement(Identity(PERSON), Action.SPEAK, await topology.address_of(ROOM),
                      Effect.ALLOW, authored()),
            Statement(Identity(PERSON), Action.VIEW, await topology.address_of(ROOM),
                      Effect.ALLOW, authored()),
        ),
        operation_id="revoke-person",
    )).status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    refused = await pipeline.run(message=MESSAGE, durable=True)
    assert not refused.decision.engage
    assert refused.decision.reason == "sender_not_allowed"
