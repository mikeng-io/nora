"""Edit and withdrawal durability through the real bridge queue, Redis, and PostgreSQL."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from nora.access import IdentityAccess
from nora.app.bridge_queue import DbSpeakingLocks, StreamReader, WorkRunner, stream_name
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import EditTarget, NormalizedMessage, Touch
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import (
    BRIDGE_WORK,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
)
from nora.people.app.managed import ManagedServices
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.queue import CONSUMER_GROUP, StreamProducer, ensure_group
from nora.platform.bridge.rehydrate import message_to_dict
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord

pytestmark = pytest.mark.integration

KEY = b"test-correlation-key"
PLATFORM, ACCOUNT, CONV = "signal", "+00000000001", "g-bridge"
SENDER = "+00000000002"
ALT_SENDER = "aci:sender-2"
OTHER_SENDER = "+00000000009"


def _envelope(
    body: str,
    ts: int,
    *,
    sender_id: str = SENDER,
    dedupe_suffix: str | None = None,
    edit_of: EditTarget | None = None,
    touch: Touch | None = None,
    kind: str = "message",
) -> Envelope:
    msg = NormalizedMessage(
        platform=PLATFORM,
        conversation_id=CONV,
        conversation_type="group",
        sender_id=sender_id,
        sender_name="Sender",
        timestamp=ts,
        body=body,
        raw={"dataMessage": {"message": body}},
        message_id=f"m{ts}",
        edit_of=edit_of,
        touch=touch,
    )
    sk = canonical_source_key(
        PLATFORM, ACCOUNT, CONV, kind, dedupe_suffix or f"{ts}",
    )
    return Envelope(
        platform=PLATFORM,
        account_key=ACCOUNT,
        kind=kind,
        source_key=sk,
        event_id=event_id(sk, key=KEY, key_version=1),
        conversation_id=CONV,
        conversation_type="group",
        sender_id=sender_id,
        sender_name="Sender",
        sent_ms=ts,
        received_ms=ts + 1,
        queued_ms=ts + 2,
        time_quality="upstream",
        message=message_to_dict(msg),
        admission_rev=1,
    )


@pytest.fixture
async def bridge(clean_pg_url, redis_client):
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    stream = stream_name(PLATFORM, ACCOUNT)
    await ensure_group(redis_client, stream)
    yield store, redis_client, stream
    await store._engine.dispose()


def _reader(redis_client, store, stream, *, consumer: str | None = None) -> StreamReader:
    return StreamReader(
        platform=PLATFORM, account_key=ACCOUNT, redis=redis_client, store=store,
        consumer=consumer,
    )


def _runner(store, redis_client, harness, **kw: Any) -> WorkRunner:
    return WorkRunner(
        store=store,
        redis=redis_client,
        ingest=harness.handler._dispatcher._ingest,
        engagement=harness._engagement,
        slots=harness._engagement._slots,
        db_locks=DbSpeakingLocks(store),
        adapters={PLATFORM: harness.sink},
        metrics=harness.metrics,
        **kw,
    )


async def _pending(redis_client, stream) -> int:
    info = await redis_client.xpending(stream, CONSUMER_GROUP)
    return info["pending"] if isinstance(info, dict) else info[0]


async def _produce(redis_client, stream, env: Envelope) -> str:
    sid, _ = await StreamProducer(redis_client, stream).enqueue(env)
    return sid


async def _wait_event(store: SqlBridgeStore, eid: str) -> dict[str, Any]:
    for _ in range(150):
        row = await store.event(eid)
        if row is not None:
            return row
        await asyncio.sleep(0.05)
    raise TimeoutError(f"event {eid} never registered")


async def _register_event(store, redis_client, stream, env: Envelope) -> None:
    await _produce(redis_client, stream, env)
    reader = _reader(redis_client, store, stream)
    task = asyncio.create_task(reader._read())
    try:
        await _wait_event(store, env.event_id)
    finally:
        reader.stop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _make_due(store: SqlBridgeStore, work_id: int) -> None:
    async with store._engine.begin() as conn:
        await conn.execute(
            sa.update(BRIDGE_WORK)
            .where(BRIDGE_WORK.c.id == work_id)
            .values(due_at=sa.text("now() - interval '1 second'"))
        )


async def _work_rows(store: SqlBridgeStore, *, event_id: str | None = None,
                     kind: str | None = None) -> list[dict[str, Any]]:
    stmt = sa.select(BRIDGE_WORK).order_by(BRIDGE_WORK.c.id)
    if event_id is not None:
        stmt = stmt.where(BRIDGE_WORK.c.event_id == event_id)
    if kind is not None:
        stmt = stmt.where(BRIDGE_WORK.c.kind == kind)
    async with store._engine.connect() as conn:
        return [dict(r) for r in (await conn.execute(stmt)).mappings().all()]


async def _managed_access() -> tuple[IdentityAccess, FakeBindingStore]:
    bindings = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    room_id = room_scope_id(PLATFORM, CONV)
    topology = FakeTopologySource(
        rooms={room_id: ("unit-a", True)},
        units={"unit-a": "ws-main"},
        workspaces={"ws-main"},
    )
    registry = FakeIdentityRegistry()
    services = ManagedServices(
        bindings, statements, grants, topology, registry, FakeLinkRequests(),
    )
    await bindings.register(
        person=ManagedPerson(person_id="person_sender", lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id="acct-sender",
            person_id="person_sender",
            platform=PLATFORM,
            identifiers=frozenset({
                Identifier(platform=PLATFORM, kind="phone", value=SENDER),
                Identifier(platform=PLATFORM, kind="uuid", value=ALT_SENDER),
            }),
            state=AccountState.BOUND,
        ),
    )
    registry.identities["person_sender"] = {
        "id": "kratos-sender", "state": "active", "traits": {},
    }
    addr = await topology.address_of(Scope(ScopeKind.ROOM, room_id))
    assert addr is not None
    await statements.change(
        add=(
            Statement(Identity("person_sender"), Action.SPEAK, addr, Effect.ALLOW, authored()),
        ),
        operation_id="seed-sender",
    )
    await services.authority.publish()
    access = IdentityAccess(
        bindings=bindings, authority=services.authority,
        topology=topology, registry=registry,
    )
    return access, bindings


async def test_edit_turn_payload_matches_without_and_with_crash(bridge, harness):
    """Way 1: an edit commits its handoff snapshot in the same transaction as the edit row,
    so a crash before turn enqueue resumes with the same turn payload instead of edit_stale."""
    store, redis, stream = bridge
    runner = _runner(store, redis, harness)

    # Pin the clean (no-crash) turn payload for an engaging edit.
    orig_clean = _envelope("hello room", 1000)
    edit_clean = _envelope(
        "nora check this", 1005, dedupe_suffix="edit-clean",
        edit_of=EditTarget(sent_ts=1000),
    )
    for env in (orig_clean, edit_clean):
        await _register_event(store, redis, stream, env)
        work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
        assert work is not None
        await runner._execute(work)

    clean_turns = await _work_rows(store, event_id=edit_clean.event_id, kind="turn")
    assert len(clean_turns) == 1
    clean_payload = clean_turns[0]["payload"]
    assert clean_payload["message"]["timestamp"] == 1000
    assert clean_payload["message"]["message_id"] == "m1000"
    assert clean_payload["message_row_id"] is None
    assert clean_payload["decision"]["engage"] is True

    # Now crash right after append_edit + tx_hook commit, before the turn obligation commits.
    orig_crash = _envelope("hello again", 2000)
    await _register_event(store, redis, stream, orig_crash)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)

    edit_crash = _envelope(
        "nora check this", 2005, dedupe_suffix="edit-crash",
        edit_of=EditTarget(sent_ts=2000),
    )
    await _register_event(store, redis, stream, edit_crash)
    real_observe = runner._maybe_observe_sender

    def crash_after_edit(_work: Any, _env: Any) -> None:
        raise RuntimeError("crash after append_edit commit")

    runner._maybe_observe_sender = crash_after_edit  # type: ignore[method-assign]
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    assert await _pending(redis, stream) == 1

    # Replay after crash: resumes from the committed handoff, never replays as edit_stale.
    runner._maybe_observe_sender = real_observe  # type: ignore[method-assign]
    await _make_due(store, work.id)
    retry = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert retry is not None and retry.id == work.id
    await runner._execute(retry)

    crash_turns = await _work_rows(store, event_id=edit_crash.event_id, kind="turn")
    assert len(crash_turns) == 1
    resumed_payload = crash_turns[0]["payload"]
    assert resumed_payload["message"]["timestamp"] == 2000
    assert resumed_payload["message"]["message_id"] == "m2000"
    assert resumed_payload["message"]["body"] == clean_payload["message"]["body"]
    assert resumed_payload["decision"] == clean_payload["decision"]
    assert resumed_payload["message_row_id"] == clean_payload["message_row_id"]
    assert resumed_payload["occasion"] == clean_payload["occasion"]

    ev = await store.event(edit_crash.event_id)
    assert ev is not None
    assert ev["payload"]["handoff"]["person"] is None
    assert ev["payload"]["handoff"]["unit"] is None
    assert ev["payload"]["handoff"]["row_id"] is None

    async with store._engine.connect() as conn:
        edits = (await conn.execute(sa.select(MESSAGE_EDIT))).all()
    assert len(edits) == 2  # one for edit_clean, one for edit_crash
    assert await _pending(redis, stream) == 0

    # Non-engaging edit after crash records once and opens no turn.
    quiet_edit = _envelope(
        "just a typo fix", 2010, dedupe_suffix="edit-quiet",
        edit_of=EditTarget(sent_ts=2005),
    )
    await _register_event(store, redis, stream, quiet_edit)
    runner._maybe_observe_sender = crash_after_edit  # type: ignore[method-assign]
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    runner._maybe_observe_sender = real_observe  # type: ignore[method-assign]
    await _make_due(store, work.id)
    retry = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert retry is not None
    await runner._execute(retry)
    assert await _work_rows(store, event_id=quiet_edit.event_id, kind="turn") == []
    assert await _pending(redis, stream) == 0
    async with store._engine.connect() as conn:
        kept = (await conn.execute(
            sa.select(MESSAGE_EDIT.c.body).where(MESSAGE_EDIT.c.ts == 2010))).scalars().all()
    assert kept == ["just a typo fix"]


async def test_edit_and_withdrawal_wait_during_identity_hold_then_succeed(bridge, harness):
    """Way 2: a temporary identity hold reparks edits and withdrawals as sender_unavailable
    without spending an attempt, and both succeed once the hold clears."""
    store, redis, stream = bridge
    access, bindings = await _managed_access()
    harness.handler._dispatcher._ingest._access = access
    runner = _runner(store, redis, harness, access=access)

    # Record original message from primary Signal identifier.
    orig = _envelope("original text", 3000, sender_id=SENDER)
    await _register_event(store, redis, stream, orig)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)

    # Hold the person's identity, then deliver an engaging edit from their other identifier.
    await bindings.hold_identity(person_id="person_sender", operation_id="op-republish")
    edit = _envelope(
        "nora please answer", 3005, sender_id=ALT_SENDER, dedupe_suffix="edit-held",
        edit_of=EditTarget(sent_ts=3000),
    )
    await _register_event(store, redis, stream, edit)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)

    rows = await _work_rows(store, event_id=edit.event_id, kind="ingest")
    assert rows[0]["state"] == "pending"
    assert rows[0]["attempts"] == 0
    assert (rows[0]["result"] or {}).get("waiting_for") == "sender_unavailable"
    async with store._engine.connect() as conn:
        assert (await conn.execute(sa.select(MESSAGE_EDIT))).all() == []

    # Release the hold and retry: edit records once and opens one turn.
    await bindings.release_identity_hold(person_id="person_sender", operation_id="op-republish")
    await _make_due(store, work.id)
    retry = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert retry is not None and retry.id == work.id
    await runner._execute(retry)

    async with store._engine.connect() as conn:
        assert len((await conn.execute(sa.select(MESSAGE_EDIT))).all()) == 1
    assert len(await _work_rows(store, event_id=edit.event_id, kind="turn")) == 1
    assert await _pending(redis, stream) == 0

    # Hold again and deliver a Signal withdrawal from the alternate identifier.
    await bindings.hold_identity(person_id="person_sender", operation_id="op-republish-2")
    delete_env = _envelope(
        "", 3010, sender_id=ALT_SENDER, dedupe_suffix="del-held", kind="delete",
        touch=Touch(kind="delete", target=EditTarget(sent_ts=3000)),
    )
    await _register_event(store, redis, stream, delete_env)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)

    del_rows = await _work_rows(store, event_id=delete_env.event_id, kind="ingest")
    assert del_rows[0]["state"] == "pending"
    assert del_rows[0]["attempts"] == 0
    assert (del_rows[0]["result"] or {}).get("waiting_for") == "sender_unavailable"
    async with store._engine.connect() as conn:
        assert (await conn.execute(sa.select(MESSAGE_DELETE))).all() == []

    await bindings.release_identity_hold(person_id="person_sender", operation_id="op-republish-2")
    await _make_due(store, work.id)
    retry = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert retry is not None and retry.id == work.id
    await runner._execute(retry)

    async with store._engine.connect() as conn:
        assert len((await conn.execute(sa.select(MESSAGE_DELETE))).all()) == 1
        hidden = (await conn.execute(
            sa.select(MESSAGES.c.hidden_at).where(MESSAGES.c.ts == 3000)
        )).scalar_one()
    assert hidden is not None
    assert await _work_rows(store, event_id=delete_env.event_id, kind="turn") == []
    assert await _pending(redis, stream) == 0


async def _run_next(store, runner) -> Any:
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    return work


@pytest.mark.parametrize("sender_id", [SENDER, ALT_SENDER])
async def test_an_edit_outlasts_a_sender_lookup_that_keeps_failing(
    bridge, harness, caplog, sender_id,
):
    """The author matches and only the sender's name cannot be read: the edit waits without
    spending attempts, however long that lasts, then is recorded with its turn."""
    store, redis, stream = bridge
    access, _ = await _managed_access()
    harness.handler._dispatcher._ingest._access = access
    runner = _runner(store, redis, harness, access=access)
    await _register_event(store, redis, stream, _envelope("original text", 3000))
    await _run_next(store, runner)

    real_resolve = access.resolve_ref

    async def fail_resolve(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError(f"identity store is down [parameters: {SENDER}]")

    access.resolve_ref = fail_resolve  # type: ignore[method-assign]
    edit = _envelope("nora please answer", 3005, sender_id=sender_id,
                     dedupe_suffix="edit-no-name", edit_of=EditTarget(sent_ts=3000))
    await _register_event(store, redis, stream, edit)
    for _ in range(7):
        work = await _run_next(store, runner)
        rows = await _work_rows(store, event_id=edit.event_id, kind="ingest")
        assert (rows[0]["state"], rows[0]["attempts"]) == ("pending", 0)
        await _make_due(store, work.id)

    access.resolve_ref = real_resolve  # type: ignore[method-assign]
    await _run_next(store, runner)
    async with store._engine.connect() as conn:
        bodies = (await conn.execute(sa.select(MESSAGE_EDIT.c.body))).scalars().all()
    assert bodies == ["nora please answer"]
    assert "edit sender lookup failed" in caplog.text and SENDER not in caplog.text
    assert len(await _work_rows(store, event_id=edit.event_id, kind="turn")) == 1
    assert await _pending(redis, stream) == 0


async def test_an_older_edit_never_holds_the_room_up_while_its_sender_is_held(bridge, harness):
    """A newer revision is on record, so an older one is stale whoever wrote it: it ends at once
    and the next message runs."""
    store, redis, stream = bridge
    access, bindings = await _managed_access()
    harness.handler._dispatcher._ingest._access = access
    runner = _runner(store, redis, harness, access=access)
    newer = _envelope("newer", 3005, dedupe_suffix="edit-newer",
                      edit_of=EditTarget(message_id="m3000"))
    for env in (_envelope("original text", 3000), newer):
        await _register_event(store, redis, stream, env)
        await _run_next(store, runner)

    await bindings.hold_identity(person_id="person_sender", operation_id="op-republish")
    older = _envelope("older", 3003, sender_id=ALT_SENDER, dedupe_suffix="edit-older",
                      edit_of=EditTarget(message_id="m3000"))
    after = _envelope("a later message", 3010)
    for env in (older, after):
        await _register_event(store, redis, stream, env)
    await _run_next(store, runner)
    rows = await _work_rows(store, event_id=older.event_id, kind="ingest")
    assert (rows[0]["result"] or {}).get("outcome") == "edit_stale"
    await _run_next(store, runner)
    rows = await _work_rows(store, event_id=after.event_id, kind="ingest")
    assert rows[0]["state"] == "done"


async def test_a_reaction_whose_sender_cannot_be_read_gives_up_and_lets_the_room_go_on(
    bridge, harness, caplog,
):
    """A reaction needs no author check, so a lookup that keeps failing spends its attempts as any
    failure does; the next message then runs."""
    store, redis, stream = bridge
    access, _ = await _managed_access()
    harness.handler._dispatcher._ingest._access = access
    runner = _runner(store, redis, harness, access=access)
    await _register_event(store, redis, stream, _envelope("original text", 3000))
    await _run_next(store, runner)

    real_resolve = access.resolve_ref

    async def fail_resolve(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError(f"identity store is down [parameters: {SENDER}]")

    access.resolve_ref = fail_resolve  # type: ignore[method-assign]
    react = _envelope("", 3010, dedupe_suffix="react-no-name", kind="reaction",
                      touch=Touch(kind="reaction", target=EditTarget(sent_ts=3000), emoji="👍"))
    after = _envelope("a later message", 3020)
    for env in (react, after):
        await _register_event(store, redis, stream, env)
    for _ in range(6):
        work = await _run_next(store, runner)
        rows = await _work_rows(store, event_id=react.event_id, kind="ingest")
        assert work.id == rows[0]["id"]
        if rows[0]["state"] == "failed_retained":
            break
        assert rows[0]["state"] == "retryable_failure"
        await _make_due(store, work.id)
    assert rows[0]["state"] == "failed_retained"
    assert "actor lookup failed" in caplog.text and SENDER not in caplog.text

    access.resolve_ref = real_resolve  # type: ignore[method-assign]
    await _run_next(store, runner)
    rows = await _work_rows(store, event_id=after.event_id, kind="ingest")
    assert rows[0]["state"] == "done"
    assert await _pending(redis, stream) == 0


async def test_restart_registers_pending_original_across_pages_before_new_edit(bridge, harness):
    """Way 3: a newly elected StreamReader drains every page of delivered-but-unregistered
    pending entries in stream order before reading new entries."""
    store, redis, stream = bridge
    # 51 filler messages + the original (52 total > XAUTOCLAIM page size of 50).
    for i in range(51):
        await _produce(redis, stream, _envelope(f"filler {i}", 4000 + i))
    orig = _envelope("before restart", 4100)
    await _produce(redis, stream, orig)

    # Dead reader received all 52 entries (now pending, idle ~0ms) and died before registering.
    batch = await redis.xreadgroup(CONSUMER_GROUP, "dead-reader", {stream: ">"}, count=60)
    assert sum(len(entries) for _, entries in batch) == 52

    # Edit arrives after the restart as a new stream entry.
    edit = _envelope(
        "nora after restart", 4105, dedupe_suffix="edit-restart",
        edit_of=EditTarget(sent_ts=4100),
    )
    await _produce(redis, stream, edit)

    reader = _reader(redis, store, stream, consumer="new-reader")
    task = asyncio.create_task(reader._read())
    try:
        await _wait_event(store, edit.event_id)
    finally:
        reader.stop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    orig_work = await _work_rows(store, event_id=orig.event_id, kind="ingest")
    edit_work = await _work_rows(store, event_id=edit.event_id, kind="ingest")
    assert len(orig_work) == 1 and len(edit_work) == 1
    assert orig_work[0]["id"] < edit_work[0]["id"]

    # Execute all ingest work in order through the real WorkRunner.
    runner = _runner(store, redis, harness)
    while True:
        work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
        if work is None:
            break
        await runner._execute(work)

    async with store._engine.connect() as conn:
        edits = (await conn.execute(sa.select(MESSAGE_EDIT))).all()
    assert len(edits) == 1
    assert len(await _work_rows(store, event_id=edit.event_id, kind="turn")) == 1
    assert await _pending(redis, stream) == 0


async def test_failed_edit_lookup_and_write_retry_and_succeed(bridge, harness, caplog):
    """Way 4: failed target lookups and failed edit writes end as audit_refused and retry,
    recording the edit or reaction once when storage recovers."""
    store, redis, stream = bridge
    runner = _runner(store, redis, harness)
    audit = harness.handler._dispatcher._ingest._audit

    orig = _envelope("original message", 5000)
    await _register_event(store, redis, stream, orig)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)

    edit = _envelope(
        "nora retry this", 5005, dedupe_suffix="edit-retry",
        edit_of=EditTarget(sent_ts=5000),
    )
    await _register_event(store, redis, stream, edit)

    real_find = audit.find_edited
    real_append_edit = audit.append_edit

    async def fail_find(**_kw: Any) -> Any:
        raise RuntimeError(f"db read blip [parameters: {SENDER}]")

    async def fail_append_edit(**_kw: Any) -> None:
        raise RuntimeError(f"db write blip [parameters: {SENDER}]")

    # Attempt 1: lookup raises -> retryable_failure (audit_refused), not edit_orphaned.
    audit.find_edited = fail_find  # type: ignore[method-assign]
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    rows = await _work_rows(store, event_id=edit.event_id, kind="ingest")
    assert rows[0]["state"] == "retryable_failure"
    assert (rows[0]["result"] or {}).get("outcome") == "audit_refused"
    assert await _pending(redis, stream) == 1

    # Attempt 2: write raises -> retryable_failure (audit_refused), not failed_retained.
    audit.find_edited = real_find  # type: ignore[method-assign]
    audit.append_edit = fail_append_edit  # type: ignore[method-assign]
    await _make_due(store, work.id)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    rows = await _work_rows(store, event_id=edit.event_id, kind="ingest")
    assert rows[0]["state"] == "retryable_failure"
    assert (rows[0]["result"] or {}).get("outcome") == "audit_refused"
    assert await _pending(redis, stream) == 1

    # Attempt 3: storage recovered -> recorded once, one turn, acked.
    audit.append_edit = real_append_edit  # type: ignore[method-assign]
    await _make_due(store, work.id)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    async with store._engine.connect() as conn:
        assert len((await conn.execute(sa.select(MESSAGE_EDIT))).all()) == 1
    assert len(await _work_rows(store, event_id=edit.event_id, kind="turn")) == 1
    assert await _pending(redis, stream) == 0

    # Reaction lookup failure also retries and records once.
    react = _envelope(
        "", 5010, dedupe_suffix="react-retry", kind="reaction",
        touch=Touch(kind="reaction", target=EditTarget(sent_ts=5000), emoji="👍"),
    )
    await _register_event(store, redis, stream, react)
    audit.find_edited = fail_find  # type: ignore[method-assign]
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    r_rows = await _work_rows(store, event_id=react.event_id, kind="ingest")
    assert r_rows[0]["state"] == "retryable_failure"
    assert (r_rows[0]["result"] or {}).get("outcome") == "audit_refused"

    audit.find_edited = real_find  # type: ignore[method-assign]
    await _make_due(store, work.id)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    async with store._engine.connect() as conn:
        assert len((await conn.execute(sa.select(MESSAGE_REACTION))).all()) == 1
    assert await _work_rows(store, event_id=react.event_id, kind="turn") == []
    assert await _pending(redis, stream) == 0
    assert "edit append failed" in caplog.text and SENDER not in caplog.text


async def test_forged_orphaned_and_redelivered_edits_still_end_as_before(bridge, harness):
    """Controls: forged edits are refused at once, missing originals are dropped, and
    true redeliveries still end as edit_stale."""
    store, redis, stream = bridge
    runner = _runner(store, redis, harness)

    orig = _envelope("original", 6000, sender_id=SENDER)
    await _register_event(store, redis, stream, orig)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)

    # Truly forged edit (different sender, no hold) -> edit_refused at once.
    forged = _envelope(
        "nora forged", 6001, sender_id=OTHER_SENDER, dedupe_suffix="forged",
        edit_of=EditTarget(message_id="m6000"),
    )
    await _register_event(store, redis, stream, forged)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    f_rows = await _work_rows(store, event_id=forged.event_id, kind="ingest")
    assert (f_rows[0]["result"] or {}).get("outcome") == "edit_refused"
    assert await _work_rows(store, event_id=forged.event_id, kind="turn") == []

    # Edit whose original does not exist -> edit_orphaned at once.
    orphan = _envelope(
        "nora orphan", 6002, dedupe_suffix="orphan",
        edit_of=EditTarget(sent_ts=999999),
    )
    await _register_event(store, redis, stream, orphan)
    work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
    assert work is not None
    await runner._execute(work)
    o_rows = await _work_rows(store, event_id=orphan.event_id, kind="ingest")
    assert (o_rows[0]["result"] or {}).get("outcome") == "edit_orphaned"
    assert await _work_rows(store, event_id=orphan.event_id, kind="turn") == []

    # Valid edit followed by true redelivery (different event, same edit timestamp) -> edit_stale.
    valid = _envelope(
        "nora once", 6005, dedupe_suffix="valid-1",
        edit_of=EditTarget(sent_ts=6000),
    )
    redelivery = _envelope(
        "nora once", 6005, dedupe_suffix="valid-redelivery",
        edit_of=EditTarget(sent_ts=6000),
    )
    for env in (valid, redelivery):
        await _register_event(store, redis, stream, env)
        work = await store.claim_next(owner="w-test", lease_seconds=60, kinds=frozenset({"ingest"}))
        assert work is not None
        await runner._execute(work)

    r_rows = await _work_rows(store, event_id=redelivery.event_id, kind="ingest")
    assert (r_rows[0]["result"] or {}).get("outcome") == "edit_stale"
    assert len(await _work_rows(store, event_id=valid.event_id, kind="turn")) == 1
    assert await _work_rows(store, event_id=redelivery.event_id, kind="turn") == []
    async with store._engine.connect() as conn:
        assert len((await conn.execute(sa.select(MESSAGE_EDIT))).all()) == 1
    assert await _pending(redis, stream) == 0
