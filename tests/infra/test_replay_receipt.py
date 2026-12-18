"""Coverage and durable receipts over the actual historical wake inputs."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.fetched_page import FetchedPage
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import room_key
from nora.infra.sql import graph_replay_prepare
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_REPLAY_RECEIPT,
    GRAPH_STIMULUS,
    REGISTRY,
)
from nora.infra.sql.fetched_pages import SqlFetchedPageStore
from nora.infra.sql.graph_replay_prepare import (
    backfill_receipt_inputs,
    bootstrap_ready,
    receipt_batch,
)
from nora.infra.sql.graph_replay_schema import (
    GRAPH_REPLAY_READY_INPUT,
    GRAPH_REPLAY_RECEIPT_INPUT,
    GRAPH_REPLAY_UNKNOWN_INPUT,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    SOCIAL_ITEM,
    SOURCE_HEALTH,
)
from nora.memory import wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.query_engine_session import SqlGraphRead
from tests.infra.test_item_registration import _FixedRevisions, _registration
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

LATER = AT + timedelta(minutes=1)


def receipts(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return wire.replay_receipts(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )


async def receipt_rows(scenario):
    table = GRAPH_REPLAY_RECEIPT
    async with scenario.engine.connect() as conn:
        return (await conn.execute(sa.select(table).order_by(
            table.c.clock, table.c.recorded_at,
        ))).mappings().all()


async def test_replay_receipt_input_backfill_parity(scenario):
    table = GRAPH_REPLAY_RECEIPT_INPUT
    store = receipts(scenario)
    await store.record(UNIT, "one", AT, {"shared": "messages", "first": "messages"})
    await store.record(UNIT, "two", LATER, {"shared": "messages"})
    await store.record("other-unit", "one", AT, {"shared": "messages"})
    async with scenario.engine.begin() as conn:
        # A pre-expansion receipt has no materialized members.
        await conn.execute(sa.delete(table))
        failed_batch = await conn.begin_nested()
        await receipt_batch(conn, None)
        await failed_batch.rollback()
        assert await conn.scalar(sa.select(sa.func.count()).select_from(table)) == 0
    assert await backfill_receipt_inputs(scenario.engine) == 1
    await backfill_receipt_inputs(scenario.engine)
    async with scenario.engine.connect() as conn:
        assert set((await conn.execute(sa.select(table))).all()) == {
            (UNIT, "shared", "one"), (UNIT, "shared", "two"), (UNIT, "first", "one"),
            ("other-unit", "shared", "one"),
        }
    with pytest.raises(sa.exc.IntegrityError):
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.insert(table).values(
                unit="unregistered-unit", graph_id="shared", pass_id="one",  # noqa: S106
            ))


async def test_replay_ready_index_bootstrap(scenario):
    engine = scenario.engine
    ready = GRAPH_REPLAY_READY_INPUT
    ids = [f"covered-{n:04}" for n in range(1400)]
    later = ("later", "last")
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": gid, "unit": UNIT, "kind": "item", "table_name": "messages"}
            for gid in (*ids, *later, "own")
        ])
        await conn.execute(sa.insert(MESSAGES), [
            {
                "platform": "signal", "conversation_id": ROOM, "conversation_type": "group",
                "sender_id": "synthetic", "ts": n, "body": "generated",
                "unit": UNIT, "graph_id": gid, "is_nora": int(gid == "own"),
                "occurred_at": AT + timedelta(seconds=n),
            }
            for n, gid in enumerate((*ids, *later, "own"))
        ])
        await conn.execute(sa.insert(REGISTRY).values(
            id="health", unit=UNIT, kind="item", table_name="source_health",
        ))
        await conn.execute(sa.insert(SOURCE_HEALTH).values(
            source="presence", scope="generated", event="poll", outcome="ok", at_ms=1,
            graph_id="health", unit=UNIT, occurred_at=AT,
        ))
    await receipts(scenario).record(UNIT, "historical", AT, dict.fromkeys(ids, "messages"))
    await backfill_receipt_inputs(engine)
    assert await bootstrap_ready(engine) == {UNIT: {}}
    assert await bootstrap_ready(engine) == {UNIT: {}}
    async with engine.connect() as conn:
        result = await conn.scalars(sa.select(ready.c.graph_id).where(ready.c.unit == UNIT)
                                    .order_by(ready.c.event_time, ready.c.graph_id))
        assert result.all() == list(later)


async def test_replay_ready_bootstrap_never_readmits_a_forgotten_item(scenario):
    visible, denied = "ready-visible-control", "ready-forgotten"
    for graph_id in (visible, denied):
        await scenario.item(graph_id, at=AT)
    graph, engine = scenario.graph, scenario.engine
    ready = GRAPH_REPLAY_READY_INPUT.c
    selected = sa.select(ready.graph_id).where(
        ready.unit == UNIT, ready.graph_id.in_((visible, denied)),
    )
    await bootstrap_ready(engine)
    async with engine.connect() as conn:
        assert set(await conn.scalars(selected)) == {visible, denied}
    intake = SqlMemoryIntake(engine, _registration(), graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=(denied,), at=AT)
    await bootstrap_ready(engine)
    async with engine.connect() as conn:
        assert set(await conn.scalars(selected)) == {visible}


async def test_replay_ready_scan_releases_writer_lock(scenario, monkeypatch):
    await scenario.item("generated-ready")
    rebuild = graph_replay_prepare._ready_unit

    async def observe(conn, unit, emission):
        async with scenario.engine.begin() as writer:
            key = sa.func.hashtextextended(f"graph-replay:{unit}", 0)
            assert await writer.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(key)))
        return await rebuild(conn, unit, emission)

    monkeypatch.setattr(graph_replay_prepare, "_ready_unit", observe)
    assert await bootstrap_ready(scenario.engine) == {UNIT: {}}


NORA_ID = "generated-nora-platform-id"


NORA_ID = "generated-nora-platform-id"


async def _message(conn, graph_id, *, ts, body, sender="generated-sender", is_nora=0,
                   hidden_at=None):
    await conn.execute(sa.insert(REGISTRY).values(
        id=graph_id, unit=UNIT, kind="item", table_name="messages",
    ))
    return await conn.scalar(sa.insert(MESSAGES).values(
        platform="signal", conversation_id=ROOM, conversation_type="group", origin_room=ROOM,
        sender_id=sender, ts=ts, body=body, unit=UNIT, graph_id=graph_id, is_nora=is_nora,
        hidden_at=hidden_at, occurred_at=AT, asserted_at=AT,
    ).returning(MESSAGES.c.id))


async def _touch(conn, table, graph_id, parent, *, sender, at, **extras):
    await conn.execute(sa.insert(REGISTRY).values(
        id=graph_id, unit=UNIT, kind="item", table_name=table.name,
    ))
    await conn.execute(sa.insert(table).values(
        **extras, message_id=parent, ts=int(at.timestamp() * 1000), graph_id=graph_id,
        unit=UNIT, occurred_at=at, origin_room=ROOM,
        **({} if table is MESSAGE_EDIT else {"sender_id": sender}),
    ))


async def test_touch_inputs_mirror_live_registration(scenario):
    deleted_at = LATER + timedelta(minutes=1)
    hidden = int(deleted_at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        await _message(conn, "nora-message", ts=1, body="generated own", sender=NORA_ID,
                       is_nora=1)
        # Deleted by its sender at `deleted_at`: touched before, at and after that.
        parent = await _message(conn, "deleted-parent", ts=2, body="generated secret parent",
                                hidden_at=hidden)
        await _touch(conn, MESSAGE_REACTION, "reaction-before-delete", parent,
                     sender="generated-other", at=LATER, emoji="ok")
        await _touch(conn, MESSAGE_EDIT, "edit-before-delete", parent, sender=None, at=LATER,
                     body="generated secret edit")
        await _touch(conn, MESSAGE_DELETE, "delete-hides-parent", parent,
                     sender="generated-sender", at=deleted_at)
        await _touch(conn, MESSAGE_REACTION, "reaction-after-delete", parent,
                     sender="generated-other", at=deleted_at + timedelta(seconds=1), emoji="ok")
        await _touch(conn, MESSAGE_REACTION, "nora-reaction", parent, sender=NORA_ID, at=LATER,
                     emoji="ok")
        await _touch(conn, MESSAGE_DELETE, "nora-delete", parent, sender=NORA_ID, at=LATER)
        await _message(conn, "visible-message", ts=3, body="generated visible")
    assert await bootstrap_ready(scenario.engine) == {UNIT: {}}
    async with scenario.engine.connect() as conn:
        ready = GRAPH_REPLAY_READY_INPUT.c
        touches = set(await conn.scalars(sa.select(ready.graph_id).where(
            ready.source != "messages",
        )))
    assert touches == {
        "reaction-before-delete", "edit-before-delete", "delete-hides-parent",
        "reaction-after-delete",
    }


async def _fetched_page(scenario, name, *, at, room=ROOM):
    """A page `web_fetch` stored: live registration stimulates it, yet it has no replay role."""
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons), _FixedRevisions(),
    )
    await SqlFetchedPageStore(scenario.engine, registration=registration).put(page=FetchedPage(
        conversation_id=room, url=f"https://example.invalid/{name}", blob_key=name,
        fetched_at=at, expires_at=at + timedelta(days=1), provenance={},
    ))


async def _page_stimuli(scenario):
    s = GRAPH_STIMULUS.c
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(sa.func.count()).where(s.source == "fetched_pages"))


async def test_unknown_inputs_are_bounded_to_the_slice(scenario):
    await scenario.item("in-slice")
    await bootstrap_ready(scenario.engine)
    await _fetched_page(scenario, "page-before", at=AT - timedelta(hours=1))
    await _fetched_page(scenario, "page-other-room", at=AT, room=OTHER_ROOM)
    assert await _page_stimuli(scenario) == 2
    store = receipts(scenario)
    room = room_key("signal", ROOM)

    coverage = await store.coverage(UNIT, AT, since=AT, room=room)
    assert len(coverage.pending) == 1
    assert coverage.unavailable_inputs == {}
    assert coverage.unavailable_outside == {"fetched_pages": 2}
    assert await bootstrap_ready(scenario.engine) == {UNIT: {"fetched_pages": 2}}

    await _fetched_page(scenario, "page-in-slice", at=AT)
    async with scenario.engine.begin() as conn:
        # A registration without a readable row cannot be placed outside the slice.
        await conn.execute(sa.insert(REGISTRY).values(
            id="page-unreadable", unit=UNIT, kind="item", table_name="fetched_pages",
        ))
    coverage = await store.coverage(UNIT, AT, since=AT, room=room)
    assert coverage.unavailable_inputs == {"fetched_pages": 1}

    await bootstrap_ready(scenario.engine)
    coverage = await store.coverage(UNIT, AT, since=AT, room=room)
    assert len(coverage.pending) == 1
    assert coverage.unavailable_inputs == {"fetched_pages": 2}
    assert coverage.unavailable_outside == {"fetched_pages": 2}


async def test_social_item_ready_without_stimulus(scenario):
    taken = LATER
    async with scenario.engine.begin() as conn:
        for graph_id, exposure in (("post-visible", "external"), ("post-operator", "operator"),
                                   ("post-revoked", "external")):
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=UNIT, kind="item", table_name="social_item",
            ))
            await conn.execute(sa.insert(SOCIAL_ITEM).values(
                graph_id=graph_id, unit=UNIT, network="instagram", item_id=graph_id,
                account="fixture-social", source_kind="post", person=PERSON,
                identities=[PERSON], origin="poll", taken_at=taken, seen_at=LATER,
                occurred_at=taken, asserted_at=LATER, caption="Generated post",
                exposure=exposure,
            ))
        await conn.execute(sa.insert(REGISTRY).values(
            id="synthetic-forget", unit=UNIT, kind="item", table_name="forget_request",
        ))
        await conn.execute(sa.text("""
            INSERT INTO forget_request (author, targets, delete_now, graph_id, unit)
            VALUES ('fixture', ARRAY['post-revoked'], false, 'synthetic-forget', :unit)
        """), {"unit": UNIT})
    scenario.policy = replace(scenario.policy, conversations=tuple(
        replace(room, home_room=True) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()
    ))
    await bootstrap_ready(scenario.engine)
    coverage = await receipts(scenario).coverage(UNIT, taken)
    assert [(item.graph_id, item.clock, key) for item, key in coverage.pending] == [
        ("post-visible", taken, None),
    ]
    assert coverage.not_observable == {"post-operator": "operator_exposure"}
    assert coverage.unavailable_inputs == {}


async def test_replay_coverage_matches_live_stimulus_admission(scenario):
    await scenario.item("seeded")
    await bootstrap_ready(scenario.engine)
    await scenario.item("new-stimulus", at=LATER)
    await scenario.item("context-only", at=LATER)
    await scenario.item("future-visible", at=LATER + timedelta(seconds=1))
    stimuli = SqlGraphStimuli(scenario.engine)
    await stimuli.append(GraphStimulus(UNIT, "new_item", "new-stimulus", LATER, "messages"))
    await stimuli.append(GraphStimulus(UNIT, "dependency", "context-only", LATER, "messages"))
    await stimuli.append(GraphStimulus(
        UNIT, "new_item", "future-visible", LATER + timedelta(seconds=1), "messages",
    ))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_REPLAY_UNKNOWN_INPUT), [
            {"unit": UNIT, "graph_id": f"unknown-{n}", "source": "watch_result"} for n in (1, 2)
        ])
    coverage = await receipts(scenario).coverage(UNIT, LATER)
    assert [item.graph_id for item, _ in coverage.pending] == ["seeded", "new-stimulus"]
    assert coverage.unavailable_inputs == {"watch_result": 2}


async def test_replay_coverage_resumes_exactly_once_at_cursor(scenario, monkeypatch):
    ids = tuple(f"page-{index:03}" for index in range(258))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": key, "unit": UNIT, "kind": "item", "table_name": "messages"}
            for key in ids
        ])
        await conn.execute(sa.insert(MESSAGES), [
            {
                "unit": UNIT, "graph_id": key, "occurred_at": LATER,
                "origin_room": ROOM, "body": "Generated replay input",
                "platform": "signal", "conversation_id": ROOM,
                "conversation_type": "group", "sender_id": "generated", "ts": index + 1,
            }
            for index, key in enumerate(ids)
        ])
    await bootstrap_ready(scenario.engine)
    page = SqlGraphRead.replay_page
    cursors = []

    async def arrival(read, after, since=None):
        cursors.append(after)
        result = await page(read, after, since)
        if len(cursors) == 1:
            await scenario.item("late-arrival", at=AT)
            await SqlGraphStimuli(scenario.engine).append(
                GraphStimulus(UNIT, "new_item", "late-arrival", AT, "messages")
            )
        return result

    monkeypatch.setattr(SqlGraphRead, "replay_page", arrival)
    store = receipts(scenario)
    first = await store.coverage(UNIT, LATER)
    assert cursors == [None, (LATER, ids[255])]
    assert tuple(item.graph_id for item, _ in first.pending) == ids

    await store.record(UNIT, "first-page", LATER, dict.fromkeys(ids[:256], "digest"))
    resumed = await store.coverage(UNIT, LATER)
    assert tuple(item.graph_id for item, _ in resumed.pending) == ("late-arrival", *ids[256:])


async def test_replay_receipt_membership_is_atomic(scenario):
    await scenario.item("eligible")
    await bootstrap_ready(scenario.engine)
    store = receipts(scenario)
    engine = scenario.engine.sync_engine

    def fail_removal(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("DELETE FROM graph_replay_ready_input"):
            raise sa.exc.OperationalError(statement, parameters, RuntimeError("synthetic failure"))

    sa.event.listen(engine, "before_cursor_execute", fail_removal)
    try:
        with pytest.raises(sa.exc.OperationalError, match="synthetic failure"):
            await store.record(UNIT, "settlement", AT, {"eligible": "generated-digest"})
    finally:
        sa.event.remove(engine, "before_cursor_execute", fail_removal)
    assert await receipt_rows(scenario) == []
    async with scenario.engine.connect() as conn:
        assert (await conn.execute(sa.select(GRAPH_REPLAY_RECEIPT_INPUT))).all() == []
    coverage = await store.coverage(UNIT, AT)
    assert [item.graph_id for item, _ in coverage.pending] == ["eligible"]
    await store.record(UNIT, "settlement", AT, {"eligible": "generated-digest"})
    assert len(await receipt_rows(scenario)) == 1
    async with scenario.engine.connect() as conn:
        assert (await conn.execute(sa.select(GRAPH_REPLAY_RECEIPT_INPUT))).all() == [
            (UNIT, "eligible", "settlement"),
        ]
    assert (await store.coverage(UNIT, AT)).pending == ()
