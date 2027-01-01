"""Platform-bridge handoff against real Postgres (`docs/design/platform/README.md`).

Drives `record_intake_event` → `WorkRunner._execute` with the real SQL store and
harness `IngestPipeline`/`EngagementPipeline`."""

import asyncio
from dataclasses import replace

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.bridge_queue import WorkRunner
from nora.app.bridge_reader import INTAKE_STREAM, record_intake_event
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    MembershipState,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import EditTarget, NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from nora.people import RoomManagement
from nora.people.app.managed import ManagedServices
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.rehydrate import message_to_dict
from nora.testing import ScriptedTurn
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import noras_ids

pytestmark = pytest.mark.integration

KEY = b"test-correlation-key"
PLATFORM, ACCOUNT, CONV = "signal", "+00000000001", "g-bridge"


def _msg(body: str, ts: int, *, mentions: frozenset[str] = frozenset(),
         edit_of: EditTarget | None = None) -> dict:
    return message_to_dict(NormalizedMessage(
        platform=PLATFORM, conversation_id=CONV, conversation_type="group",
        sender_id="+00000000002", sender_name="Sender", timestamp=ts,
        body=body, raw={"dataMessage": {"message": body}}, message_id=f"m{ts}",
        mentions=mentions, edit_of=edit_of))


def _envelope(body: str, ts: int, *, dedupe_suffix: str | None = None,
              receipt: dict | None = None, key_version: int = 1,
              mentions: frozenset[str] = frozenset(),
              edit_of: EditTarget | None = None) -> Envelope:
    sk = canonical_source_key(
        PLATFORM, ACCOUNT, CONV, "message", dedupe_suffix or f"{ts}")
    return Envelope(
        platform=PLATFORM, account_key=ACCOUNT, kind="message",
        source_key=sk, event_id=event_id(sk, key=KEY, key_version=key_version),
        conversation_id=CONV, conversation_type="group",
        sender_id="+00000000002", sender_name="Sender", sent_ms=ts,
        received_ms=ts + 1, queued_ms=ts + 2, time_quality="upstream",
        message=_msg(body, ts, mentions=mentions, edit_of=edit_of),
        receipt=receipt, admission_rev=1)


@pytest.fixture
async def bridge(clean_pg_url):
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    yield store
    await store._engine.dispose()


def _runner(store, harness, **kw) -> WorkRunner:
    return WorkRunner(
        store=store,
        ingest=harness.handler._dispatcher._ingest,
        engagement=harness._engagement,
        slots=harness._engagement._slots,
        adapters={PLATFORM: harness.sink},
        metrics=harness.metrics, **kw)


async def _register_event(store, env: Envelope):
    return await record_intake_event(store, env)


async def test_signal_event_flows_audit_and_work(bridge, harness):
    store = bridge
    env = _envelope("hello room", 1000)
    await _register_event(store, env)

    event = await store.event(env.event_id)
    assert event is not None and event["stream"] == INTAKE_STREAM

    runner = _runner(store, harness)
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    assert work is not None and work.kind == "ingest"
    await runner._execute(work)

    # The audit row + the mapping landed under one commit (the tx_hook stamped
    # the row id onto the event payload inside append's own transaction).
    event = await store.event(env.event_id)
    assert event["payload"]["message_row_id"]
    async with store._engine.connect() as conn:
        rows = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.id == event["payload"]["message_row_id"]))).all()
    assert len(rows) == 1
    assert event["state"] == "done"


async def test_projection_revision_survives_registration_and_ingest(bridge, harness):
    store = bridge
    revision = (1 << 53) - 1
    env = replace(_envelope("revision boundary", 1002), admission_rev=revision)
    await _register_event(store, env)

    event = await store.event(env.event_id)
    assert event is not None and event["admission_rev"] == revision
    work = await store.claim_next(owner="revision-worker", lease_seconds=60)
    assert work is not None and work.kind == "ingest"
    await _runner(store, harness)._execute(work)

    event = await store.event(env.event_id)
    assert event["admission_rev"] == revision
    assert event["payload"]["message_row_id"]
    assert event["state"] == "done"


async def test_duplicate_delivery_registers_once(bridge):
    store = bridge
    env = _envelope("twice", 1001)
    first = await _register_event(store, env)
    second = await _register_event(store, env)
    assert second.event_id == first.event_id
    async with store._engine.connect() as conn:
        work_rows = (await conn.execute(sa.select(BRIDGE_WORK))).all()
    assert len(work_rows) == 1  # one ingest obligation, not two


async def test_audit_hook_rolls_back_atomically(bridge, harness):
    """A hook that raises inside append's transaction leaves NO row: no
    message, no stamped mapping — the work retries clean, not half-written."""
    store = bridge
    env = _envelope("boom", 1002)
    await _register_event(store, env)

    real_run = harness.handler._dispatcher._ingest.run

    async def exploding_hook(conn, row_id, context):
        raise RuntimeError("hook fault")

    class ExplodingIngest:
        async def run(self, *, message, tx_hook=None, durable=False, waited=False):
            return await real_run(message=message, tx_hook=exploding_hook,
                                  durable=durable)

    runner = _runner(store, harness)
    runner._ingest = ExplodingIngest()
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    await runner._execute(work)
    async with store._engine.connect() as conn:
        assert (await conn.execute(sa.select(MESSAGES))).all() == []
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work.id))).mappings().one()
    assert row["state"] == "retryable_failure"


async def test_audit_failure_is_retryable_not_silence(bridge, harness):
    """A swallowed audit failure (`audit_refused`) retires as a typed failure,
    never an `intentional_skip`. The fault is a tx_hook explosion — the
    same-commit write the bridge adds to the audit append — because
    `db_append_fails` only fails `is_nora=True` appends and can never reach
    an inbound user message's audit write."""
    store = bridge
    env = _envelope("lost write", 1003)
    await _register_event(store, env)

    real_run = harness.handler._dispatcher._ingest.run

    async def exploding_hook(conn, row_id, context):
        raise RuntimeError("hook fault")

    class ExplodingIngest:
        async def run(self, *, message, tx_hook=None, durable=False, waited=False):
            return await real_run(message=message, tx_hook=exploding_hook,
                                  durable=durable)

    runner = _runner(store, harness)
    runner._ingest = ExplodingIngest()
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    await runner._execute(work)
    # The event stays OPEN while its obligation retries — `failed_retained`
    # is the terminal answer after attempts exhaust, not the first failure's.
    event = await store.event(env.event_id)
    assert event["state"] == "open"
    async with store._engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work.id))).mappings().one()
    assert row["state"] == "retryable_failure"
    assert row["result"]["outcome"] == "audit_refused"


async def test_reclaim_after_committed_audit_does_not_duplicate_message(
        bridge, harness, monkeypatch):
    """Crash after audit commit before work completion: reclaim skips re-ingest,
    re-derives the gate, and finishes with one audit row."""
    store = bridge
    env = _envelope("crash window", 1004)
    await _register_event(store, env)
    runner = _runner(store, harness)
    runner._gate = harness.handler._dispatcher._ingest._policy
    orig_observe = runner._maybe_observe_sender
    monkeypatch.setattr(runner, "_maybe_observe_sender",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("killed")))
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    await runner._execute(work)

    # Reclaim: the committed-audit replay guard skips re-ingest, re-derives the
    # gate, and finishes idempotently.
    monkeypatch.setattr(runner, "_maybe_observe_sender", orig_observe)
    async with store._engine.begin() as conn:
        await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work.id).values(due_at=sa.text("now() - interval '1 second'")))
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    await runner._execute(work)
    async with store._engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work.id))).mappings().one()
        assert len((await conn.execute(sa.select(MESSAGES))).all()) == 1
    assert row["state"] == "done"


async def test_turn_reclaim_after_started_action_is_uncertain_not_replayed(
        bridge, harness):
    """A turn whose first attempt STARTED an action must not re-run the model:
    reclaim marks it `uncertain` and the engagement pipeline is never re-entered."""
    store = bridge
    env = _envelope("nora reply please", 1005)
    await _register_event(store, env)
    runner = _runner(store, harness)
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    await runner._execute(work)  # ingest → engages → turn obligation

    turn = await store.claim_next(owner="w-test", lease_seconds=60)
    assert turn is not None and turn.kind == "turn"
    # Simulate a first attempt that STARTED a send then died: the action row
    # is the durable witness. A second attempt must fence, not replay.
    owner = f"w-{turn.id}"
    async with store._engine.begin() as conn:
        await store.reserve_action(
            conn, action_id=f"{owner}:send:0", platform=PLATFORM,
            account_key=ACCOUNT, owner_kind="work", owner_id=owner,
            owner_generation=turn.generation, op="send",
            request={"text": "partial"}, message_id=None)
        await store.action_state(conn, f"{owner}:send:0", "started")
    calls = []
    real_durable = harness._engagement.run_durable

    async def spy(*a, **kw):
        calls.append(1)
        return await real_durable(*a, **kw)

    harness._engagement.run_durable = spy
    await runner._execute(turn)
    assert calls == []  # never re-entered
    async with store._engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == turn.id))).mappings().one()
    assert row["state"] == "uncertain"
    assert harness.sink.sent == []  # no blind resend


async def test_turn_runs_admission_persisted_before_effects(
        bridge, harness_factory):
    """run_durable persists the admission verdict inside the work row BEFORE
    any send — a reclaimed attempt reuses it instead of re-debouncing."""
    h = await harness_factory(script=[ScriptedTurn(
        tool_calls=[("message_send", {"text": "bridge reply"})],
        final_text="bridge reply")])
    store = bridge
    env = _envelope("nora say something", 1006)
    await _register_event(store, env)
    runner = _runner(store, h)
    await runner._execute(await store.claim_next(owner="w-test", lease_seconds=60))

    turn = await store.claim_next(owner="w-test", lease_seconds=60)
    await runner._execute(turn)
    await h.drain()
    async with store._engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == turn.id))).mappings().one()
    assert row["state"] == "done"
    assert (row["result"] or {}).get("admission", {}).get("verdict") \
        in ("RUN_NOW", "QUEUED", "ACCEPTED")
    # The send really went through the action path, not around it.
    assert h.sink.texts == ["bridge reply"]


async def test_concurrent_claims_skip_locked(bridge):
    """Two claimants must not take the same row: SKIP LOCKED is the fencing."""
    store = bridge
    for i in range(3):
        await _register_event(store, _envelope(f"m{i}", 2000 + i))
    async with store._engine.begin() as conn:
        last = (await conn.execute(sa.select(sa.func.max(BRIDGE_WORK.c.id)))).scalar_one()
        await conn.execute(sa.update(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == last).values(conversation_id="g-other"))
    a, b = await asyncio.gather(
        store.claim_next(owner="a", lease_seconds=60),
        store.claim_next(owner="b", lease_seconds=60))
    assert a is not None and b is not None
    assert {a.conversation_id, b.conversation_id} == {"g-bridge", "g-other"}
    # The second arrival of the first conversation waits for the one still running.
    assert await store.claim_next(owner="c", lease_seconds=60) is None


class _CommitGateStore(SqlBridgeStore):
    """Named failure injection for the claim commit window: runs the REAL
    `claim_next` — the row genuinely commits `running` — then suspends the
    receipt on `gate`. A cancel delivered while the gate is held is the
    state a kill inside the commit leaves: claim landed, receipt never
    delivered to the caller."""

    def __init__(self, engine, *, gate: asyncio.Event) -> None:
        super().__init__(engine)
        self._gate = gate

    async def claim_next(self, **kw):  # type: ignore[no-untyped-def]
        work = await super().claim_next(**kw)
        if work is not None:
            await self._gate.wait()
        return work


async def test_claim_cancelled_while_receipt_in_flight_reparks_committed_row(
        bridge, harness, clean_pg_url):
    """A cancel inside the claim commit used to orphan the row `running`
    under a dead owner until lease expiry: `work` bound only AFTER the
    await returned, so the receipt was unreachable. The claim must instead
    be shielded and its receipt awaited, then reparked."""
    store = bridge
    async with store._engine.begin() as conn:
        await store.enqueue_work(
            conn, event_id=None, kind="ingest", ordinal=0,
            platform=PLATFORM, account_key=ACCOUNT, conversation_id=CONV,
            payload={})

    gate = asyncio.Event()
    gated = _CommitGateStore(create_async_engine(clean_pg_url), gate=gate)
    try:
        runner = _runner(gated, harness)
        task = asyncio.ensure_future(
            runner._claim_next(frozenset({"ingest"})))
        # Hold until the claim COMMITTED — `running` in the database, the
        # receipt suspended on the gate.
        for _ in range(150):
            async with gated._engine.connect() as conn:
                row = (await conn.execute(sa.select(BRIDGE_WORK))).one()
            if row.state == "running":
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("claim never committed")
        task.cancel()
        gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with gated._engine.connect() as conn:
            row = (await conn.execute(sa.select(BRIDGE_WORK))).one()
        # The committed claim was reparked — not orphaned `running` under a
        # dead owner until lease expiry.
        assert row.state == "pending" and row.lease_owner is None
    finally:
        await gated._engine.dispose()


async def test_receipt_is_bridge_owned_no_app_obligation(bridge, harness):
    """An envelope carrying `receipt` produces NO app-side receipt
    obligation: the queued ack is emitted by the bridge's producer once per
    canonical event. The app enqueues nothing — a second receipt workflow
    would double-send across retries and key rotation."""
    store = bridge
    env = _envelope("with receipt", 1007, receipt={"emoji": "👍"})
    await _register_event(store, env)

    runner = _runner(store, harness)
    await runner._execute(await store.claim_next(owner="w-test", lease_seconds=60))
    async with store._engine.connect() as conn:
        kinds = [r.kind for r in
                 (await conn.execute(sa.select(BRIDGE_WORK))).all()]
    assert "receipt" not in kinds  # bridge owns it; the app never queues one


async def test_reserve_action_one_execute_under_concurrency(bridge):
    """Two simultaneous callers on one action_id: exactly ONE gets 'execute'
    (prepared→started CAS), the other gets 'replay' — never two effects."""
    store = bridge
    req = {"op": "send", "target": {"id": "g-bridge"}, "text": "once"}

    async def attempt(owner_id: str, generation: int):
        async with store._engine.begin() as conn:
            return await store.reserve_action(
                conn, action_id="a-race", platform=PLATFORM,
                account_key=ACCOUNT, owner_kind="work", owner_id=owner_id,
                owner_generation=generation, op="send", request=req)

    r1, r2 = await asyncio.gather(attempt("w-1", 1), attempt("w-1", 1))
    verdicts = sorted(v for v, _ in (r1, r2))
    assert verdicts == ["execute", "replay"], (r1, r2)


async def test_reserve_action_rejects_stale_generation_and_foreign_owner(
        bridge):
    store = bridge
    req = {"op": "send", "target": {"id": "g-bridge"}, "text": "once"}
    async with store._engine.begin() as conn:
        verdict, _ = await store.reserve_action(
            conn, action_id="a-fence", platform=PLATFORM,
            account_key=ACCOUNT, owner_kind="work", owner_id="w-9",
            owner_generation=1, op="send", request=req)
    assert verdict == "execute"
    async with store._engine.begin() as conn:
        # A reclaimed work (generation bump) re-reserving the SAME action_id:
        # "replay", never a second execute — the effect is already started.
        verdict, row = await store.reserve_action(
            conn, action_id="a-fence", platform=PLATFORM,
            account_key=ACCOUNT, owner_kind="work", owner_id="w-9",
            owner_generation=2, op="send", request=req)
    assert verdict == "replay" and row["state"] == "started"
    async with store._engine.begin() as conn:
        # A foreign owner asking for the same action_id is a conflict.
        verdict, _ = await store.reserve_action(
            conn, action_id="a-fence", platform=PLATFORM,
            account_key=ACCOUNT, owner_kind="otp_challenge", owner_id="o-1",
            owner_generation=None, op="send", request=req)
    assert verdict == "conflict"


# `!!!member` over durable ingress: the explicit-command occasion survives
# the bridge — enqueued off the VERIFIED message (never the engage gate),
# rehydrated as `room_command`, ending in a supported terminal disposition.
CMD_ROOM = Scope(ScopeKind.ROOM, room_scope_id(PLATFORM, CONV))


async def _managed_room() -> tuple[RoomManagement, FakeBindingStore]:
    """Real `RoomManagement` over the managed fakes; the sender is the room's operator."""
    bindings = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore(statements)
    topology = FakeTopologySource(
        rooms={room_scope_id(PLATFORM, CONV): ("unit-a", False)},
        units={"unit-a"},
    )
    registry = FakeIdentityRegistry()
    services = ManagedServices(
        bindings, statements, grants, topology, registry, FakeLinkRequests()
    )
    management = RoomManagement(services, own_ids=noras_ids)
    await bindings.register(
        person=ManagedPerson(
            person_id="person_op", lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id="acct-op", person_id="person_op", platform=PLATFORM,
            identifiers=frozenset({Identifier(
                platform=PLATFORM, kind="phone", value="+00000000002")}),
            state=AccountState.BOUND,
        ))
    registry.identities["person_op"] = {
        "id": "kratos-op", "state": "active", "traits": {}}
    addr = await topology.address_of(CMD_ROOM)
    assert addr is not None
    await statements.change(
        add=(
            Statement(Identity("person_op"), Action.MANAGE_MEMBERS, addr, Effect.ALLOW, authored()),
            Statement(Identity("person_op"), Action.MANAGE_GRANTS, addr, Effect.ALLOW, authored()),
        ),
        operation_id="seed-op",
    )
    return management, bindings


async def _claim_kind(store, kind: str, *, owner="w-test"):
    """Claim rows until one of `kind` comes up (siblings may interleave)."""
    for _ in range(6):
        work = await store.claim_next(owner=owner, lease_seconds=60)
        if work is None:
            return None
        if work.kind == kind:
            return work
    return None


async def test_a_bare_room_command_is_bridged_as_command_work_and_replies(
        bridge, harness_factory):
    """The bare-command guard: revert the `room_command` branch in
    `_run_ingest` and no turn work exists — this goes red on `turn is
    None`. A `!!!member` with no trigger must not wait on `decision.engage`."""
    management, bindings = await _managed_room()
    harness = await harness_factory(room_commands=management)
    store = bridge
    env = _envelope("!!!member register", 1010,
                    mentions=frozenset({"+00000000009"}))
    await _register_event(store, env)

    runner = _runner(store, harness, room_command=management.is_command)
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    assert work is not None and work.kind == "ingest"
    await runner._execute(work)

    # The command became durable turn work carrying its occasion, off the
    # verified message — engage stayed False; nothing else could have routed it.
    turn = await _claim_kind(store, "turn")
    assert turn is not None
    assert turn.payload["occasion"] == "room_command"
    assert turn.payload["decision"]["engage"] is False
    assert turn.payload["message"]["body"] == "!!!member register"
    await runner._execute(turn)

    async with store._engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == turn.id))).mappings().one()
    assert row["state"] == "done"
    assert row["result"]["disposition"] == "message_send"
    assert [text for _, text in harness.sink.sent] == [
        "registered — they don't have access to this room yet"]
    # The explicit occasion is model-free, and the effect really applied.
    assert harness.agents_constructed == 0
    assert any(m.state is MembershipState.MEMBER
               for m in await bindings.members_of(CMD_ROOM))


async def test_a_tagged_room_command_still_rides_the_command_occasion(
        bridge, harness_factory):
    """A command that ALSO carries the trigger (`nora` is the trigger text)
    is still a command: engage=True in the decision, `room_command` in the
    payload, no model turn behind it."""
    management, _bindings = await _managed_room()
    harness = await harness_factory(room_commands=management)
    store = bridge
    env = _envelope("!!!member add nora", 1011)
    await _register_event(store, env)

    runner = _runner(store, harness, room_command=management.is_command)
    work = await store.claim_next(owner="w-test", lease_seconds=60)
    assert work is not None and work.kind == "ingest"
    await runner._execute(work)

    turn = await _claim_kind(store, "turn")
    assert turn is not None
    assert turn.payload["occasion"] == "room_command"
    assert turn.payload["decision"]["engage"] is True
    await runner._execute(turn)

    async with store._engine.connect() as conn:
        row = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == turn.id))).mappings().one()
    assert row["state"] == "done"
    # A rendered answer reached the room and no model was ever invoked.
    assert len(harness.sink.sent) == 1
    assert harness.agents_constructed == 0


async def test_ordinary_and_edited_bridge_messages_never_become_command_work(
        bridge, harness_factory):
    """Negative controls on the SAME predicate: an ordinary message and an
    edit carrying `!!!member` text are both verified non-commands — no
    command work, no reply, no model."""
    management, _bindings = await _managed_room()
    harness = await harness_factory(room_commands=management)
    store = bridge
    ordinary = _envelope("hello room", 1012)
    edited = _envelope("!!!member add", 1013, edit_of=EditTarget(sent_ts=5))
    await _register_event(store, ordinary)
    await _register_event(store, edited)

    runner = _runner(store, harness, room_command=management.is_command)
    for _env in (ordinary, edited):
        work = await _claim_kind(store, "ingest")
        assert work is not None
        await runner._execute(work)

    async with store._engine.connect() as conn:
        rows = (await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.event_id.in_([ordinary.event_id, edited.event_id]))
        )).mappings().all()
    assert not any(r["kind"] == "turn" for r in rows)
    assert harness.sink.sent == []
    assert harness.agents_constructed == 0
