"""Canonical SQL versions retain effects absent from the final active view."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.rebuilt.autonomous_journey import _receipts, read_messages
from nora.access import IdentityAccess
from nora.app.adoption import backfill
from nora.domain.models import PersonRef
from nora.domain.notes import NoteSupersedeReason
from nora.domain.stimuli import NewStimulus
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.notes import SqlNoteStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import BRIDGE_ACTION, LEGACY_ENTITY, MESSAGES
from nora.infra.sql.stimuli import SqlStimulusStore
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.subject import sandbox_as_of
from nora.subject.effects import effect_boundary, prepare_effect_reads, read_effects
from nora.subject.environment import IsolatedServices
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

NOW = 2_000_000_000_000


async def note(store):
    return await store.create(unit="generated-unit", title="Generated open venue question",
        description="The generated venue is undecided.", uncertainty="Which venue?",
        closing_condition="A generated venue is selected.", established_in="generated-room",
        body="## Decided\n\n## Open\n- Which generated venue? [1]",
        established_by="generated-cognition", now_ms=NOW, anchor_entity_ids=("Miles",))


async def effects(engine, boundary, events=()):
    return await read_effects(engine, since=boundary, unit="generated-unit",
        rooms=(("signal", "generated-room"),), profile_keys=(), events=list(events))


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("reader", ["delivery_receipts", "effect_history", "journey_receipts"])
async def test_journey_evidence_omits_forgotten_delivery(
    scenario, clean_pg_url, pg_template, mode, reader,
):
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
        if reader == "delivery_receipts":
            return await read_messages(SimpleNamespace(database_url=url))
        if reader == "journey_receipts":
            return await _receipts(SimpleNamespace(database_url=url))
        engine = create_sql_engine(url)
        try:
            return await read_effects(
                engine, since=boundary, unit=UNIT,
                rooms=(("signal", ROOM),), profile_keys=(), events=[],
            )
        finally:
            await engine.dispose()

    before = str(await evidence(clean_pg_url))
    assert sentinel in before and control in before
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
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
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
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
            restored = create_sql_engine(url)
            try:
                await adopt(restored)
            finally:
                await restored.dispose()
    else:
        await adopt(scenario.engine)


@pytest.mark.asyncio
async def test_versions_survive_creation_retirement_withdrawal_and_deletion(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        notes = SqlNoteStore(engine)
        boundary = await effect_boundary(engine)
        stimulus = await SqlStimulusStore(engine).append(stimulus=NewStimulus(
            unit="generated-unit", kind="message", item="message", ref="messages:1",
            at_ms=1000, platform="signal", conversation_id="generated-room"), recorded_at_ms=1000)
        opened = await note(notes)
        assert await notes.supersede(key="generated-unit", target=opened.id, replaced_by=None,
            because=NoteSupersedeReason.RETIRED_CLOSED, source=None, now_ms=NOW + 1) == 1
        assert await notes.standing(unit="generated-unit") == ()
        result = await effects(engine, boundary)
        assert result["status"] == "observed"
        assert any(row["source"] == "stimulus" and row["row"]["id"] == stimulus
                   for row in result["items"])
        history = [row for row in result["items"] if row["source"] == "row_history"
                   and row["row"]["table_name"] == "note"]
        assert [row["operation"] for row in history] == ["insert", "update"]
        assert history[0]["row"]["image"]["retired_at"] is None
        assert history[-1]["row"]["image"]["retired_at"] == NOW + 1
        assert any(row["source"] == "note_revision" for row in result["items"])
        await check_consumers(result)
        deletion = await effect_boundary(engine)
        async with engine.begin() as conn:
            await conn.execute(sa.insert(LEGACY_ENTITY).values(id="generated-ephemeral-entity",
                unit="generated-unit", kind="place", name="Generated deleted venue"))
            await conn.execute(sa.delete(LEGACY_ENTITY).where(
                LEGACY_ENTITY.c.id == "generated-ephemeral-entity"))
        removed = await effects(engine, deletion)
        assert any(row["source"] == "row_history" and row["operation"] == "delete"
                   and row["row"]["image"]["id"] == "generated-ephemeral-entity"
                   for row in removed["items"])
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_refused_tool_effects_keep_domain_and_transport_outcomes_separate(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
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


async def check_consumers(result):
    import html
    import json

    from scripts.cognition_loop.cases import Expectation
    from scripts.cognition_loop.html import _did
    from scripts.cognition_loop.judges import judge_expectation
    from scripts.cognition_loop.state import StateDiff, UnitState

    note = next(row for row in result["items"] if row["kind"] == "note")

    class Judges:
        def __init__(self):
            self.served, self.calls = {}, []
            self.ref = note["ref"]

        async def call(self, model, instruction, payload):
            self.calls.append(payload)
            self.served[model] = [{"x-omniroute-model": model}]
            return json.dumps({"verdict": "met", "reason": "Generated lifecycle control",
                               "entry_ids": [self.ref]})

    judges = Judges()
    expectation = Expectation(0, "must", "note", "Generated note was created and retired.")
    from tests.integration.subject.evidence_fixtures import judge_trajectory

    trajectory = judge_trajectory(effects=result)
    args = (judges, ("a", "b"), expectation, StateDiff(kinds={}), UnitState(kinds={}), trajectory)
    verdict = await judge_expectation(*args)
    assert verdict.verdict == "PASS" and len(judges.calls) == 2
    assert all(payload["effects"] == result for payload in judges.calls)
    rendered = _did({"trajectory": trajectory})
    assert html.escape(json.dumps(result, indent=2, ensure_ascii=False, default=str)) in rendered
    judges.ref = "note:row_history:unshown-generated-version"
    assert (await judge_expectation(*args)).verdict == "ERROR"


async def standing_read_plan(engine, boundary):
    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql

    from nora.infra.sql.schema import STANDING_REVISION

    queries = []

    def capture(conn, clause, multiparams, params, execution_options):
        if isinstance(clause, sa.sql.Select) and clause.get_final_froms() == [STANDING_REVISION]:
            queries.append(clause)

    event.listen(engine.sync_engine, "before_execute", capture)
    try:
        result = await effects(engine, boundary)
    finally:
        event.remove(engine.sync_engine, "before_execute", capture)
    [query] = queries
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    async with engine.connect() as conn:
        plan = await conn.scalar(sa.text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql))
    return result, plan[0]["Plan"]


def visited(plan):
    own = (plan.get("Actual Rows", 0) + plan.get("Rows Removed by Filter", 0)) * plan.get(
        "Actual Loops", 1) if plan.get("Relation Name") == "standing_revision" else 0
    return own + sum(visited(child) for child in plan.get("Plans", []))


@pytest.mark.asyncio
async def test_effect_reads_do_not_rescan_old_unrelated_revisions(clean_pg_url):
    from datetime import UTC, datetime

    from nora.infra.sql.schema import STANDING_REVISION

    engine = create_sql_engine(clean_pg_url)
    counts = []
    try:
        async with IsolatedServices(database_url=clean_pg_url, applications={}) as environment:
            await prepare_effect_reads(engine, environment)
        for size in (1_000, 6_000):
            async with engine.begin() as conn:
                await conn.execute(sa.insert(STANDING_REVISION), [{
                    "platform": "signal",
                    "conversation_id": "generated-room" if i % 2 else "another-generated-room",
                    "body": "Generated unrelated standing", "fold_count": 1, "updated_at": 1,
                    "recorded_at": datetime(2000, 1, 1, tzinfo=UTC),
                } for i in range(size)])
                await conn.execute(sa.text("ANALYZE standing_revision"))
            boundary = await effect_boundary(engine)
            async with engine.begin() as conn:
                await conn.execute(sa.insert(STANDING_REVISION).values(platform="signal",
                    conversation_id="generated-room", body="Generated owned standing",
                    fold_count=1, updated_at=NOW))
            result, plan = await standing_read_plan(engine, boundary)
            assert len([row for row in result["items"]
                        if row["source"] == "standing_revision"]) == 1
            counts.append(visited(plan))
        assert max(counts) <= 16, counts
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_effect_indexes_refuse_an_unowned_or_closed_database(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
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
async def test_cancelled_reminder_and_replaced_note_keep_their_versions(clean_pg_url):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from nora.domain.reminders import Reminder, ReminderState
    from nora.infra.sql.reminders import SqlReminderStore

    engine = create_sql_engine(clean_pg_url)
    try:
        boundary = await effect_boundary(engine)
        notes, reminders = SqlNoteStore(engine), SqlReminderStore(engine)
        original, successor = await note(notes), await note(notes)
        assert await notes.supersede(key="generated-unit", target=original.id,
            replaced_by=successor.id, because=NoteSupersedeReason.RETIRED_MERGED,
            source=None, now_ms=NOW + 1) == 1
        now = datetime.now(UTC)
        reminder = Reminder(uuid4(), "miles", "signal", "generated-room", "group",
            "Generated reminder to cancel", now, now + timedelta(hours=1),
            ReminderState.PENDING, None, None)
        await reminders.create(reminder)
        assert await reminders.cancel(reminder.id, conversation_id="generated-room")
        assert await reminders.all_pending(limit=10) == []
        result = await effects(engine, boundary)
        versions = [row["row"] for row in result["items"] if row["source"] == "row_history"]
        assert {row["image"]["state"] for row in versions
                if row["table_name"] == "reminders"} == {"pending", "cancelled"}
        replaced = [row["image"] for row in versions
                    if row["table_name"] == "note" and row["image"]["id"] == original.id]
        assert replaced[0]["replaced_by"] is None
        assert replaced[-1]["replaced_by"] == successor.id
        assert replaced[-1]["retired_at"] == NOW + 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_a_prior_delivery_action_completed_inside_the_boundary_is_retained(clean_pg_url):
    from datetime import UTC, datetime

    from nora.infra.sql.schema import BRIDGE_ACTION

    engine = create_sql_engine(clean_pg_url)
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


@pytest.mark.asyncio
async def test_preexisting_rows_stamped_after_boundary_are_not_effects(clean_pg_url):
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from nora.infra.sql.schema import (
        BRIDGE_ACTION,
        LEDGER_DECISION_REVISION,
        NOTE_REVISION,
        STANDING_REVISION,
    )

    engine = create_sql_engine(clean_pg_url)
    try:
        notes = SqlNoteStore(engine)
        opened = await note(notes)
        future = datetime.now(UTC) + timedelta(days=2)
        pre_note_rev = uuid4()
        pre_standing = uuid4()
        async with engine.begin() as conn:
            await conn.execute(sa.insert(NOTE_REVISION).values(
                id=pre_note_rev, note_id=opened.id, body="Generated pre-existing revision",
                written_at=NOW + 10, established_by="generated-prior", citations=[],
                recorded_at=future,
            ))
            await conn.execute(sa.insert(STANDING_REVISION).values(
                id=pre_standing, platform="signal", conversation_id="generated-room",
                body="Generated pre-existing standing", fold_count=1, updated_at=NOW + 10,
                recorded_at=future,
            ))
            await conn.execute(sa.insert(LEDGER_DECISION_REVISION).values(
                id="generated-decision", revision=1, unit="generated-unit", scope="room",
                platform="signal", conversation_id="generated-room", status="open",
                subject="Generated prior decision", opened_at=NOW, last_revised_at=NOW,
                body="Generated prior decision body", recorded_at=future,
            ))
            await conn.execute(sa.insert(BRIDGE_ACTION).values(
                action_id="generated-untouched-action", platform="signal",
                account_key="generated-account", owner_kind="live_invocation",
                owner_id="generated-prior", op="send",
                request={"target": {"id": "generated-room"}}, request_hash="generated-digest-1",
                state="confirmed", created_at=future, started_at=future, completed_at=future,
            ))
            await conn.execute(sa.insert(BRIDGE_ACTION).values(
                action_id="generated-updated-action", platform="signal",
                account_key="generated-account", owner_kind="live_invocation",
                owner_id="generated-prior", op="send",
                request={"target": {"id": "generated-room"}}, request_hash="generated-digest-2",
                state="prepared", created_at=future,
            ))

        boundary = await effect_boundary(engine)

        trial_note_rev = uuid4()
        trial_standing = uuid4()
        async with engine.begin() as conn:
            await conn.execute(sa.insert(NOTE_REVISION).values(
                id=trial_note_rev, note_id=opened.id, body="Generated trial revision",
                written_at=NOW + 20, established_by="generated-trial", citations=[],
            ))
            await conn.execute(sa.insert(STANDING_REVISION).values(
                id=trial_standing, platform="signal", conversation_id="generated-room",
                body="Generated trial standing", fold_count=2, updated_at=NOW + 20,
            ))
            await conn.execute(sa.insert(LEDGER_DECISION_REVISION).values(
                id="generated-decision", revision=2, unit="generated-unit", scope="room",
                platform="signal", conversation_id="generated-room", status="open",
                subject="Generated trial decision", opened_at=NOW, last_revised_at=NOW + 20,
                body="Generated trial decision body",
            ))
            await conn.execute(sa.insert(BRIDGE_ACTION).values(
                action_id="generated-trial-action", platform="signal",
                account_key="generated-account", owner_kind="live_invocation",
                owner_id="generated-trial", op="send",
                request={"target": {"id": "generated-room"}}, request_hash="generated-digest-3",
                state="confirmed", started_at=sa.func.clock_timestamp(),
                completed_at=sa.func.clock_timestamp(),
            ))
            await conn.execute(sa.update(BRIDGE_ACTION).values(
                state="confirmed", completed_at=sa.func.clock_timestamp(),
            ).where(BRIDGE_ACTION.c.action_id == "generated-updated-action"))

        result = await effects(engine, boundary)
        by_source = {
            source: [row["key"] for row in result["items"] if row["source"] == source]
            for source in (
                "note_revision", "standing_revision",
                "standing_decision_revision", "bridge_action",
            )
        }
        assert by_source["note_revision"] == [{"id": str(trial_note_rev)}]
        assert by_source["standing_revision"] == [{"id": str(trial_standing)}]
        assert by_source["standing_decision_revision"] == [
            {"id": "generated-decision", "revision": 2},
        ]
        assert sorted(key["action_id"] for key in by_source["bridge_action"]) == [
            "generated-trial-action", "generated-updated-action",
        ]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_replay_boundary_excludes_preexisting_rows_inside_and_after_window(clean_pg_url):
    from datetime import UTC, datetime
    from uuid import uuid4

    from nora.infra.sql.schema import NOTE_REVISION, STANDING_REVISION

    engine = create_sql_engine(clean_pg_url)
    try:
        notes = SqlNoteStore(engine)
        opened = await note(notes)
        window_start = datetime(2026, 9, 26, 0, 0, tzinfo=UTC)
        inside_window = datetime(2026, 9, 26, 12, 0, tzinfo=UTC)
        after_window = datetime(2026, 9, 28, 8, 56, tzinfo=UTC)
        pre_inside_note = uuid4()
        pre_after_note = uuid4()
        pre_after_standing = uuid4()
        async with engine.begin() as conn:
            await conn.execute(sa.insert(NOTE_REVISION), [
                {
                    "id": pre_inside_note, "note_id": opened.id,
                    "body": "Generated prior inside window",
                    "written_at": NOW + 1, "established_by": "generated-prior",
                    "citations": [], "recorded_at": inside_window,
                },
                {
                    "id": pre_after_note, "note_id": opened.id,
                    "body": "Generated prior after window",
                    "written_at": NOW + 2, "established_by": "generated-prior",
                    "citations": [], "recorded_at": after_window,
                },
            ])
            await conn.execute(sa.insert(STANDING_REVISION).values(
                id=pre_after_standing, platform="signal", conversation_id="generated-room",
                body="Generated prior standing after window", fold_count=1, updated_at=NOW + 2,
                recorded_at=after_window,
            ))

        boundary = await effect_boundary(engine, at=window_start)

        trial_note = uuid4()
        trial_standing = uuid4()
        trial_at = datetime(2026, 9, 26, 15, 0, tzinfo=UTC)
        async with engine.begin() as conn:
            await conn.execute(sa.insert(NOTE_REVISION).values(
                id=trial_note, note_id=opened.id, body="Generated trial note inside window",
                written_at=NOW + 3, established_by="generated-trial", citations=[],
                recorded_at=trial_at,
            ))
            await conn.execute(sa.insert(STANDING_REVISION).values(
                id=trial_standing, platform="signal", conversation_id="generated-room",
                body="Generated trial standing inside window", fold_count=2, updated_at=NOW + 3,
                recorded_at=trial_at,
            ))

        result = await effects(engine, boundary)
        assert [row["key"] for row in result["items"] if row["source"] == "note_revision"] == [
            {"id": str(trial_note)},
        ]
        assert [row["key"] for row in result["items"] if row["source"] == "standing_revision"] == [
            {"id": str(trial_standing)},
        ]
    finally:
        await engine.dispose()


def test_timestamped_effect_sources_cover_every_non_numeric_source():
    from nora.subject.effects import _APPEND_ONLY_TIMESTAMPED, SOURCES, _numeric

    covered = {table.name for table in _APPEND_ONLY_TIMESTAMPED} | {"bridge_action"}
    expected = {source.table for source in SOURCES if not _numeric(source)}
    assert covered == expected
