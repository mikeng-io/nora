"""Codex round-1 blockers 1, 4 and 5 — the deferred-effect seam.

Every test drives the production handoff against REAL Postgres + Redis:
`StreamProducer.enqueue` → `StreamReader._register` → `WorkRunner._execute`.
The pipelines are the harness's real `IngestPipeline`; allowlist, persons,
participation state and the speaking slot are the harness's real objects.
Only the stimulus store and `FirePath.speak` are doubles — the
shared `nora.testing` fakes or local doubles on the same contracts.

Blocker 1 — the deferred stimulus must carry the admission-time
absorption fact AND re-check current policy (room absorbed, room listed,
unit binding) before the effect runs.

Blocker 4 — a kill between the audit commit and the downstream-obligation
commit must resume from the snapshot the audit transaction persisted, never
re-ingest, never re-run the gate, and never hit `UnboundLocalError`.

Blocker 5 — participation candidates are durable ledger membership: the
note, the window close and the fire all survive a hard kill, and nothing is
reconstructed from all-message history.
"""

import asyncio
import contextlib

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from nora.access import IdentityAccess
from nora.app.bridge_queue import (
    _COMPREHEND_KINDS,
    DbSpeakingLocks,
    StreamReader,
    WorkRunner,
    stream_name,
)
from nora.domain.media import MediaRef
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.schema import (
    BRIDGE_EVENT,
    BRIDGE_WORK,
)
from nora.platform.bridge.envelope import Envelope, canonical_source_key, event_id
from nora.platform.bridge.queue import CONSUMER_GROUP, StreamProducer, ensure_group
from nora.platform.bridge.rehydrate import message_to_dict

pytestmark = pytest.mark.integration

KEY = b"test-correlation-key"
PLATFORM, ACCOUNT = "signal", "+85290000100"
# The harness identity.toml maps +852111 to person `miles`; +00000000002 is
# unmapped — both generated ids inside the declared pseudonym range.
MAPPED_SENDER = "+852111"
UNMAPPED_SENDER = "+00000000002"
ROOM = "g1"          # a listed (absorbed) room in the harness policy.toml


def _msg(body: str, ts: int, *, sender: str = UNMAPPED_SENDER,
         conversation_id: str = ROOM,
         media: tuple[MediaRef, ...] = ()) -> dict:
    return message_to_dict(NormalizedMessage(
        platform=PLATFORM, conversation_id=conversation_id,
        conversation_type="group", sender_id=sender, sender_name="Sender",
        timestamp=ts, body=body, media=media,
        raw={"dataMessage": {"message": body}}, message_id=f"m{ts}"))


def _envelope(body: str, ts: int, *, sender: str = UNMAPPED_SENDER,
              conversation_id: str = ROOM,
              media: tuple[MediaRef, ...] = ()) -> Envelope:
    sk = canonical_source_key(
        PLATFORM, ACCOUNT, conversation_id, "message", f"{ts}")
    return Envelope(
        platform=PLATFORM, account_key=ACCOUNT, kind="message",
        source_key=sk, event_id=event_id(sk, key=KEY, key_version=1),
        conversation_id=conversation_id, conversation_type="group",
        sender_id=sender, sender_name="Sender", sent_ms=ts,
        received_ms=ts + 1, queued_ms=ts + 2, time_quality="upstream",
        message=_msg(body, ts, sender=sender, conversation_id=conversation_id,
                     media=media),
        admission_rev=1)


@pytest.fixture
async def bridge(clean_pg_url, redis_client):
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    stream = stream_name(PLATFORM, ACCOUNT)
    await ensure_group(redis_client, stream)
    yield store, redis_client, stream
    await store._engine.dispose()


def _runner(store, redis_client, harness, **kw) -> WorkRunner:
    pipeline = harness.handler._dispatcher._ingest
    kw.setdefault("allowlist", pipeline._allowlist)
    persons = kw.pop("persons", None)
    kw.setdefault("access", IdentityAccess.for_files(persons, pipeline._allowlist)
                  if persons is not None else pipeline._access)
    kw.setdefault("slots", harness._engagement._slots)
    return WorkRunner(
        store=store, redis=redis_client,
        ingest=pipeline, engagement=harness._engagement,
        db_locks=DbSpeakingLocks(store),
        adapters={PLATFORM: harness.sink},
        metrics=harness.metrics, **kw)


async def _register(redis_client, store, stream, env: Envelope) -> None:
    await StreamProducer(redis_client, stream).enqueue(env)
    reader = StreamReader(platform=PLATFORM, account_key=ACCOUNT,
                          redis=redis_client, store=store)
    task = asyncio.create_task(reader._read())
    try:
        for _ in range(150):
            if await store.event(env.event_id) is not None:
                return
            await asyncio.sleep(0.1)
        raise TimeoutError(f"event {env.event_id} never registered")
    finally:
        reader.stop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _pending(redis_client, stream) -> int:
    info = await redis_client.xpending(stream, CONSUMER_GROUP)
    return info["pending"] if isinstance(info, dict) else info[0]


async def _work_rows(store):
    async with store._engine.connect() as conn:
        return (await conn.execute(sa.select(BRIDGE_WORK))).mappings().all()


async def _enqueue_work(store, *, kind: str, payload: dict,
                        conversation_id: str = ROOM) -> None:
    async with store._engine.begin() as conn:
        await store.enqueue_work(
            conn, event_id=None, kind=kind, ordinal=0, platform=PLATFORM,
            account_key=ACCOUNT, conversation_id=conversation_id,
            payload=payload)


async def _finish_state(store, work_id: int) -> dict:
    async with store._engine.connect() as conn:
        return dict((await conn.execute(sa.select(BRIDGE_WORK).where(
            BRIDGE_WORK.c.id == work_id))).mappings().one())


_PERSON_DICT = {"person_id": "miles", "name": "Miles"}


def _work_payload(ts: int, *, absorbed: bool,
                  person: dict | None = _PERSON_DICT,
                  sender: str = MAPPED_SENDER, conversation_id: str = ROOM,
                  unit: str | None = "nora"):
    return {"message": _msg("hello room", ts, sender=sender,
                            conversation_id=conversation_id),
            "person": person, "absorbed": absorbed, "row_id": 1,
            "unit": unit}




def _listed_policy(tmp_path):
    """A REAL `Policy` — the harness's pipeline allowlist is `permissive_policy`,
    which synthesizes a fresh room per call and can never express a revoke.
    The deferred recheck must read a policy object whose rooms can change."""
    from nora.policy import load_policy
    path = tmp_path / "policy.toml"
    path.write_text(
        'default = "deny"\n'
        '[[conversations]]\nplatform = "signal"\nid = "g1"\n'
        'label = "g1"\npersons = "*"\nunit = "room-g1"\n')
    return load_policy(path)


# ---------------------------------------------------------------------------
# Blocker 1 — deferred memory/stimulus honour current permission.
# ---------------------------------------------------------------------------












# ---------------------------------------------------------------------------
# Blocker 4 — resume from the committed handoff snapshot.
# ---------------------------------------------------------------------------




async def test_legacy_event_without_handoff_fails_closed(
        bridge, redis_client, harness):
    """A committed row that predates the snapshot cannot be reconstructed
    safely — `failed_retained`, never a guessed re-admission."""
    store, _, stream = bridge
    env = _envelope("old", 5101)
    await _register(redis_client, store, stream, env)
    # The event committed under an older shape: row stamped, no handoff.
    async with store._engine.begin() as conn:
        await conn.execute(sa.update(BRIDGE_EVENT).where(
            BRIDGE_EVENT.c.id == env.event_id).values(
            payload={"envelope": env.to_fields(), "message_row_id": 1}))
    runner = _runner(store, redis_client, harness)
    work = await store.claim_next(owner="w", lease_seconds=60)
    await runner._execute(work)
    row = await _finish_state(store, work.id)
    assert row["state"] == "failed_retained"
    assert row["result"]["reason"] \
        == "committed row predates handoff snapshot"


# ---------------------------------------------------------------------------
# Blocker 5 — participation membership, close and fire are durable.
# ---------------------------------------------------------------------------


async def test_a_memory_feed_row_persisted_before_it_left_ends_failed_retained(
        bridge, redis_client, harness):
    """`memory_feed` is no longer a work kind, but rows of that kind written
    before it left are still in `bridge_work`. A claimed one must end
    `failed_retained`, inspectable, never stay queued and never be dropped or
    run as something else; and no new one can be enqueued."""
    store, _, _ = bridge
    async with store._engine.begin() as conn:
        with pytest.raises(ValueError, match="unknown work kind"):
            await store.enqueue_work(
                conn, event_id=None, kind="memory_feed", ordinal=0,
                platform=PLATFORM, account_key=ACCOUNT, conversation_id=ROOM,
                payload=_work_payload(5704, absorbed=True))
    async with store._engine.begin() as conn:      # a row from before the removal
        await conn.execute(sa.insert(BRIDGE_WORK).values(
            event_id=None, kind="memory_feed", ordinal=0, platform=PLATFORM,
            account_key=ACCOUNT, conversation_id=ROOM,
            payload=_work_payload(5704, absorbed=True)))
    runner = _runner(store, redis_client, harness)
    # The production lane claim, not a hand-picked kind filter.
    work = await runner._claim_next(_COMPREHEND_KINDS)
    assert work is not None, "a legacy memory_feed row must still be claimable"
    await runner._execute(work)
    row = await _finish_state(store, work.id)
    assert row["state"] == "failed_retained"
    assert row["result"]["reason"] == "unhandled kind memory_feed"
