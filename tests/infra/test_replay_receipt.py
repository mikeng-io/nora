"""Coverage and durable receipts over the actual historical wake inputs."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.composition_wake_history import replay_wake_rooms
from nora.app.graph_replay import GraphReplay
from nora.domain.fetched_page import FetchedPage
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import room_key
from nora.infra.sql import graph_replay_prepare
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_REPLAY_RECEIPT,
    GRAPH_STIMULUS,
    REGISTRY,
    WATCH_RESULT,
)
from nora.infra.sql.cognitive_graph_store import content_digest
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
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_item_registration import _FixedRevisions, _registration
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, runner

LATER = AT + timedelta(minutes=1)


def receipts(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    return wire.replay_receipts(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        scenario.policy,
    )


class ScriptedReplay:
    def __init__(self, scenario, scripts):
        self._scenario = scenario
        self._scripts = iter(scripts)
        self.calls = []
        self.models = []

    async def run(self, claim):
        turns, limit = next(self._scripts)
        model = WakeModel(turns)
        self.calls.append(claim)
        self.models.append(model)
        scenario = self._scenario
        access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
        wake = runner(
            scenario, model, turns=limit, occasion="wake_history", offered=wire.WAKE_HISTORY_TOOLS,
            rooms=replay_wake_rooms(scenario.policy, access, scenario.engine, display_name="Nora"),
        )
        return await wake.run(claim)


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

    async def observe(conn, unit):
        async with scenario.engine.begin() as writer:
            key = sa.func.hashtextextended(f"graph-replay:{unit}", 0)
            assert await writer.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(key)))
        return await rebuild(conn, unit)

    monkeypatch.setattr(graph_replay_prepare, "_ready_unit", observe)
    assert await bootstrap_ready(scenario.engine) == {UNIT: {}}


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

    until = deleted_at + timedelta(seconds=1)
    model = ScriptedReplay(scenario, [([], 4)])
    report = await GraphReplay(receipts(scenario), 80).run(UNIT, until, model)
    assert (report.closed, report.failed, report.coverage.unavailable_inputs) == (1, None, {})
    [wake] = model.models
    assert "generated visible" in str(wake.seen)
    assert "generated secret" not in str(wake.seen)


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


async def _inspect(scenario, monkeypatch, capsys, *args):
    import json
    from contextlib import asynccontextmanager

    from nora.app import composition_wake_history
    from nora.app.graph_replay import _entry

    @asynccontextmanager
    async def dependencies(cfg, *, inspect):
        yield receipts(scenario), None, 80

    monkeypatch.setattr(composition_wake_history, "replay_dependencies", dependencies)
    code = await _entry([
        "--config", "config.example.toml", "--unit", UNIT, "--inspect", *args,
    ])
    return code, json.loads(capsys.readouterr().out)


async def test_unknown_inputs_are_bounded_to_the_slice(scenario, monkeypatch, capsys):
    await scenario.item("in-slice")
    await bootstrap_ready(scenario.engine)
    await _fetched_page(scenario, "page-before", at=AT - timedelta(hours=1))
    await _fetched_page(scenario, "page-other-room", at=AT, room=OTHER_ROOM)
    assert await _page_stimuli(scenario) == 2  # positive control: live stimulated both
    bounds = ("--until", AT.isoformat(), "--since", AT.isoformat(),
              "--room", room_key("signal", ROOM))
    # Queued live, before any rebuild: a stimulus alone never makes a page an input.
    code, report = await _inspect(scenario, monkeypatch, capsys, *bounds)
    assert (code, report["pending"]) == (0, 1)
    assert (report["unavailable_inputs"], report["unavailable_outside"]) == (
        {}, {"fetched_pages": 2},
    )
    assert await bootstrap_ready(scenario.engine) == {UNIT: {"fetched_pages": 2}}

    await _fetched_page(scenario, "page-in-slice", at=AT)
    async with scenario.engine.begin() as conn:
        # Registered without a readable row: nothing proves it outside the slice.
        await conn.execute(sa.insert(REGISTRY).values(
            id="page-unreadable", unit=UNIT, kind="item", table_name="fetched_pages",
        ))
    code, report = await _inspect(scenario, monkeypatch, capsys, *bounds)
    assert (code, report["unavailable_inputs"]) == (1, {"fetched_pages": 1})
    await bootstrap_ready(scenario.engine)
    code, report = await _inspect(scenario, monkeypatch, capsys, *bounds)
    assert (code, report["unavailable_inputs"]) == (1, {"fetched_pages": 2})
    assert report["unavailable_outside"] == {"fetched_pages": 2}

    from contextlib import asynccontextmanager

    from nora.app import composition_wake_history
    from nora.app.graph_replay import _entry

    model = ScriptedReplay(scenario, [([], 4)])

    @asynccontextmanager
    async def dependencies(cfg, *, inspect):
        assert not inspect
        yield receipts(scenario), model, 80

    monkeypatch.setattr(composition_wake_history, "replay_dependencies", dependencies)
    code = await _entry(["--config", "config.example.toml", "--unit", UNIT, *bounds])
    import json

    report = json.loads(capsys.readouterr().out)
    assert (code, report["failed"], report["closed"], model.calls) == (
        1, "unavailable_inputs", 0, [],
    )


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
        ("post-visible", taken, room_key("signal", ROOM)),
    ]
    assert coverage.not_observable == {"post-operator": "operator_exposure"}
    assert coverage.unavailable_inputs == {}


async def test_bounded_replay_batches_only_the_slice(scenario):
    await scenario.item("before-slice", "Generated earlier input", at=AT - timedelta(hours=1))
    await scenario.item("in-slice")
    await scenario.item("other-room", room=OTHER_ROOM)
    await bootstrap_ready(scenario.engine)
    read = ScriptedTurn(tool_calls=[("graph_read", {"id": "before-slice"})])
    model = ScriptedReplay(scenario, [([read], 4), ([], 4), ([], 4)])
    replay = GraphReplay(receipts(scenario), 80, since=AT, room=room_key("signal", ROOM))
    report = await replay.run(UNIT, AT, model)
    assert [[stimulus.graph_id for stimulus in wake.stimuli] for wake in model.calls] == [
        ["in-slice"],
    ]
    assert (report.closed, report.failed, report.coverage.pending) == (1, None, ())
    results = [
        part["toolResult"] for message in model.models[0].seen[-1]
        for part in message["content"] if "toolResult" in part
    ]
    assert "Generated earlier input" in str(results)
    unbounded = await receipts(scenario).coverage(UNIT, AT)
    assert [item.graph_id for item, _ in unbounded.pending] == ["before-slice", "other-room"]


async def test_bounded_replay_exit_counts_only_in_bound_pending(scenario, monkeypatch, capsys):
    import json
    from contextlib import asynccontextmanager

    from nora.app import composition_wake_history
    from nora.app.graph_replay import _entry

    await scenario.item("before-slice", at=AT - timedelta(hours=1))
    await scenario.item("in-slice")
    await bootstrap_ready(scenario.engine)
    scripted = ScriptedReplay(scenario, [([], 4), ([], 4)])

    class Arriving:
        """The first wake sees an in-bound item arrive behind it."""

        arrived = False

        async def run(self, claim):
            outcome = await scripted.run(claim)
            if not self.arrived:
                self.arrived = True
                await scenario.item("arrival", at=LATER)
                await SqlGraphStimuli(scenario.engine).append(
                    GraphStimulus(UNIT, "new_item", "arrival", LATER, "messages"),
                )
            return outcome

    wakes = iter((scripted, Arriving()))

    @asynccontextmanager
    async def dependencies(cfg, *, inspect):
        yield receipts(scenario), next(wakes), 80

    monkeypatch.setattr(composition_wake_history, "replay_dependencies", dependencies)
    bounds = ("--since", AT.isoformat(), "--room", room_key("signal", ROOM))
    base = ("--config", "config.example.toml", "--unit", UNIT)
    assert await _entry([*base, "--until", AT.isoformat(), *bounds]) == 0
    assert json.loads(capsys.readouterr().out)["pending"] == 0
    await scenario.item("second-in-slice", at=LATER)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "second-in-slice", LATER, "messages"),
    )
    assert await _entry([*base, "--until", LATER.isoformat(), *bounds]) == 1
    assert json.loads(capsys.readouterr().out)["pending"] == 1
    unbounded = await receipts(scenario).coverage(UNIT, LATER)
    assert [item.graph_id for item, _ in unbounded.pending] == ["before-slice", "arrival"]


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


async def test_a_closed_replay_records_the_exact_inputs_and_a_failed_replay_records_none(scenario):
    await scenario.item("first")
    await scenario.item("second", at=LATER)
    last = LATER + timedelta(seconds=1)
    await scenario.item("third", at=last)
    await bootstrap_ready(scenario.engine)
    store = receipts(scenario)
    replay = GraphReplay(store, 1)
    refused_to_finish = ScriptedTurn(tool_calls=[("graph_read", {"id": "second"})])
    model = ScriptedReplay(scenario, [([], 4), ([refused_to_finish], 1), ([], 4)])

    interrupted = await replay.run(UNIT, last, model)
    assert interrupted.closed == 1 and interrupted.failed == "bound"
    assert len(model.calls) == 2
    assert [item.graph_id for item, _ in interrupted.coverage.pending] == ["second", "third"]
    [saved] = await receipt_rows(scenario)
    assert (saved["unit"], saved["pass_id"], saved["clock"]) == (UNIT, model.calls[0].pass_id, AT)
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.graph_id == "first",
        ))).mappings().one()
    assert saved["inputs"] == {"first": content_digest("messages", row)}

    resumed = ScriptedReplay(scenario, [([], 4), ([], 4)])
    complete = await replay.run(UNIT, last, resumed)
    assert complete.closed == 2 and complete.failed is None
    assert complete.coverage.pending == ()
    assert [tuple(saved["inputs"]) for saved in await receipt_rows(scenario)] == [
        ("first",), ("second",), ("third",),
    ]


async def test_a_watch_result_has_no_replay_role_and_refuses_the_run(scenario):
    await scenario.item("first")
    await scenario.claim("claim")
    await write_edge(scenario, "claim", "first", "cites")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="private-watch", unit=UNIT, kind="item",
        ))
        await conn.execute(sa.insert(WATCH_RESULT).values(
            graph_id="private-watch", unit=UNIT, occurred_at=AT, origin_room=ROOM,
            watch_edge="edge:cites:claim:first", content_hash="generated-watch-hash",
            exposure="operator",
        ))
        await conn.execute(sa.insert(GRAPH_STIMULUS).values(
            unit=UNIT, kind="watched_source_changed", graph_id="private-watch",
            source="watch_result", eligible_at=AT,
        ))
    await bootstrap_ready(scenario.engine)
    model = ScriptedReplay(scenario, [([], 4)])
    report = await GraphReplay(receipts(scenario), 4).run(UNIT, AT, model)
    assert [item.graph_id for item, _ in report.coverage.pending] == ["first"]
    assert report.coverage.unavailable_inputs == {"watch_result": 1}
    assert (report.failed, report.closed, model.calls) == ("unavailable_inputs", 0, [])
    assert await receipt_rows(scenario) == []


async def test_items_from_two_rooms_are_batched_and_read_in_their_respective_rooms(scenario):
    await scenario.item("first", created_at=AT.isoformat())
    await scenario.item("second", room=OTHER_ROOM, at=LATER, created_at=LATER.isoformat())
    await bootstrap_ready(scenario.engine)
    model = ScriptedReplay(scenario, [([], 4), ([], 4)])
    report = await GraphReplay(receipts(scenario), 4).run(UNIT, LATER, model)
    assert report.closed == 2 and report.failed is None
    assert [batch.reading_room for batch in model.calls] == [
        room_key("signal", ROOM), room_key("signal", OTHER_ROOM),
    ]
    transcripts = [call.prompt().split("</transcript>", 1)[0].split("<transcript", 1)[1]
                   for call in model.models]

    agendas = [call.prompt().split("</agenda>", 1)[0].split("<agenda", 1)[1]
               for call in model.models]
    assert "second | " not in agendas[0] and "first | " not in agendas[1]
    assert 'item="first"' in transcripts[0] and 'item="second"' not in transcripts[0]
    assert 'item="second"' in transcripts[1] and 'item="first"' not in transcripts[1]


async def test_roomless_items_use_the_home_room_and_a_unit_without_one_counts_them(scenario):
    await scenario.item("roomless")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "roomless").values(
            origin_room=None,
        ))
    await bootstrap_ready(scenario.engine)
    report = await GraphReplay(receipts(scenario), 4).inspect(UNIT, AT)
    assert report.coverage.not_observable == {"roomless": "no_home_room"}
    assert report.batches == ()
    policy_rooms = tuple(
        replace(room, home_room=True) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()
    )
    scenario.policy = replace(scenario.policy, conversations=policy_rooms)
    model = ScriptedReplay(scenario, [([], 4)])
    report = await GraphReplay(receipts(scenario), 4).run(UNIT, AT, model)
    assert report.closed == 1 and report.coverage.not_observable == {}
    assert model.calls[0].reading_room == room_key("signal", ROOM)
