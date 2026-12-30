"""Run trials from a saved database at head revision and refuse older revisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from evals.case import Stimulus, Window
from evals.journey_graph import JourneyGraph
from evals.outcome import ERROR, FAIL, PASS
from evals.runner import Runner
from evals.runner_cli import OfflineRun
from nora.domain.lineage import ROW, Lineage, message
from nora.domain.run_budget import RunBudget
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, INTENTION, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_revocations import capture_restore_revocations, install_revocations_in
from nora.infra.sql.schema import (
    MESSAGES,
    ROW_HISTORY,
    TAG_DEBOUNCE_STATE,
)
from nora.infra.sql.schema_documents import DOCUMENTS
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.infra.sql.schema_registry import PLATFORM_ADDRESS, RESOURCE, TOOL_PERMIT, UNIT
from nora.infra.sql.schema_registry import ROOM as ROOM_TABLE
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.obtain import SubjectSpec
from nora.subject.sandbox import _maintenance, sandbox_database
from nora.subject.saved_state import FROM_FILE, rewind_saved_state
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    IDENTITY,
    JUDGE,
    POLICY,
    ROOM,
    GeneratedModel,
    case,
    check,
    evidence_run,
    rubrics,
    say,
)
from tests.integration.subject.test_eval_journey_runner import _FACT, _WAKES, _CognitionModel


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


async def _db_exists(source_url: str, name: str) -> bool:
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            return bool(await conn.scalar(
                sa.text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name},
            ))
    finally:
        await admin.dispose()


async def _prepare_saved(source_url: str, saved_url: str) -> None:
    overlay = await capture_restore_revocations(source_url)
    engine = create_sql_engine(saved_url)
    try:
        async with engine.begin() as conn:
            await install_revocations_in(conn, overlay)
            # A row after CUT_MS proves the saved-DB path skips template cut verification.
            await conn.execute(sa.insert(MESSAGES).values(
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                sender_id="+852111", sender_name="Miles", ts=CUT_MS + 60_000,
                body="Generated future message.", raw_json="{}", is_nora=0,
            ))
    finally:
        await engine.dispose()


def _saved_runner(
    source_url: str, saved_name: str, model: GeneratedModel, tmp_path, *,
    overrides: dict | None = None, resave_checkpoints: bool = False,
) -> Runner:
    merged = {"platforms.signal.mode": "bridge", "platforms.signal.enabled": True}
    if overrides:
        merged.update(overrides)
    spec = SubjectSpec(
        database_url="", workdir=tmp_path / "unused", policy=POLICY, identity=IDENTITY,
        overrides=merged,
    )
    return Runner(
        revocation_authority_url=source_url,
        source_url=source_url,
        template_cut=datetime.fromtimestamp(CUT_MS / 1000, UTC),
        subject=spec,
        model=model,
        judge_model=JUDGE,
        budget=RunBudget(
            max_requests=12, max_output_tokens=400_000, stop_after_total_tokens=20_000,
        ),
        rubrics=rubrics(tmp_path),
        wait_seconds=30,
        saved_database=saved_name,
        resave_checkpoints=resave_checkpoints,
    )


@pytest.mark.parametrize("offset_ms", [328_402_000, -1], ids=["future", "active"])
async def test_first_saved_turn_obeys_only_debounce_at_cut(
    clean_pg_url, pg_template, tmp_path, monkeypatch, offset_ms,
):
    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        saved_name = make_url(saved_url).database
        assert saved_name is not None
        await _prepare_saved(clean_pg_url, saved_url)
        engine = create_sql_engine(saved_url)
        try:
            stamp = CUT_MS + offset_ms
            async with engine.begin() as conn:
                await conn.execute(sa.insert(TAG_DEBOUNCE_STATE).values(
                    platform=ROOM[0], conversation_id=ROOM[1], last_allowed_at=stamp,
                    updated_at=datetime.fromtimestamp(stamp / 1000, UTC)))
                await conn.execute(sa.update(ROW_HISTORY).where(
                    ROW_HISTORY.c.table_name == TAG_DEBOUNCE_STATE.name,
                ).values(recorded_at=datetime.fromtimestamp(stamp / 1000, UTC)))
            await engine.dispose()
            model = GeneratedModel()
            runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path,
                                   overrides={"engagement.trigger.min_interval_seconds": 60})
            stimuli = (say("ask"),)
            item = case(stimuli, (check("ask", "outcome", **{"is": "delivered"}),))
            with evidence_run(tmp_path):
                trial = await runner.run(item)
            if offset_ms > 0:
                assert trial.verdict == PASS, (trial.error, trial.checks)
                assert model.requests
            else:
                assert trial.verdict == FAIL and trial.error is None
                assert trial.projections and not model.requests
            async with engine.connect() as conn:
                assert await conn.scalar(sa.select(TAG_DEBOUNCE_STATE.c.last_allowed_at)) == stamp
        finally:
            await engine.dispose()


async def test_saved_state_restores_prior_head_and_removes_future_schedule(
    clean_pg_url, pg_template,
):
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    prior, later = cut - timedelta(seconds=1), cut + timedelta(hours=1)
    async with sandbox_database(clean_pg_url, template=pg_template) as clone:
        engine = create_sql_engine(clone)
        try:
            await SqlCognitiveGraph(engine).create(INTENTION, {
                "id": "future", "unit": "generated-unit", "kind": "intention", "basis": "committed",
                "state": "open", "writer": "fixture", "exposure": "internal",
                "origin_room": ROOM[1], "asserted_at": later, "owner": "nora",
                "owed_to": "miles_novak",
                "form": "achieve", "done_when_form": "act_event", "done_when": {"act": "fixture"},
                "delivery_mode": "choose_moment",
                "trigger": {"kind": "time", "at": later.isoformat(), "zone": "UTC"},
            })
            h = ROW_HISTORY.c
            async with engine.begin() as conn:
                await conn.execute(sa.insert(TAG_DEBOUNCE_STATE).values(
                    platform=ROOM[0], conversation_id=ROOM[1],
                    last_allowed_at=CUT_MS - 1000, updated_at=prior))
                await conn.execute(sa.update(ROW_HISTORY).where(
                    h.table_name == TAG_DEBOUNCE_STATE.name,
                ).values(recorded_at=prior))
                await conn.execute(sa.update(TAG_DEBOUNCE_STATE).values(
                    last_allowed_at=CUT_MS + 3_600_000, updated_at=later))
            await rewind_saved_state(clone, CUT_MS)
            async with engine.connect() as conn:
                assert await conn.scalar(sa.select(TAG_DEBOUNCE_STATE.c.last_allowed_at)) == (
                    CUT_MS - 1000)
                assert (await conn.execute(sa.select(h.recorded_at, h.superseded_at).where(
                    h.table_name == TAG_DEBOUNCE_STATE.name,
                ))).all() == [(prior, None)]
                for key in (INTENTION.c.id, REGISTRY.c.id, GRAPH_SEARCH.c.graph_id):
                    assert await conn.scalar(sa.select(key).where(key == "future")) is None
        finally:
            await engine.dispose()


@pytest.mark.parametrize(("took", "wait"), [(0.05, 1), (60, 120)], ids=["quick", "slow"])
async def test_a_rewind_keeps_the_rooms_of_the_first_import_and_no_later_one(
    clean_pg_url, pg_template, took, wait,
):
    """Rows of the first import are younger than the cut only by their history."""
    first = datetime.fromtimestamp(CUT_MS / 1000, UTC) + timedelta(hours=30)
    later = first + timedelta(seconds=wait)
    group, room, added = uuid4(), uuid4(), uuid4()
    async with sandbox_database(clean_pg_url, template=pg_template) as clone:
        engine = create_sql_engine(clone)
        try:
            async def write(label: str, at: datetime, units: tuple, rooms: tuple,
                            also: tuple = ()) -> None:
                operation, h = uuid4(), ROW_HISTORY.c
                async with engine.begin() as conn:
                    await conn.execute(sa.insert(MANAGED_OPERATION).values(
                        operation_id=str(operation), id=operation, kind="registry_file",
                        state="complete",
                        created_at=at, updated_at=at))
                    for ids, place in ((units, "unit"), (rooms, "room")):
                        for each in ids:
                            await conn.execute(sa.insert(RESOURCE).values(
                                id=each, kind=place, operation_id=operation,
                                slug="friends" if place == "unit" else None))
                    for each in units:
                        await conn.execute(sa.insert(UNIT).values(id=each, name="Friends"))
                    for each in rooms:
                        await conn.execute(sa.insert(ROOM_TABLE).values(
                            id=each, unit_id=group, platform="signal", label=label,
                            location=False, ambient=False))
                        await conn.execute(sa.insert(PLATFORM_ADDRESS).values(
                            platform="signal", native_id=f"room-{each}", use="room", room_id=each))
                    for each in (*rooms, *also):
                        await conn.execute(sa.insert(TOOL_PERMIT).values(
                            resource_id=each, resource_kind="room", audience="group",
                            tool_server=label, allowed=True, operation_id=operation))
                    for each in also:  # A second address of a room that was there.
                        await conn.execute(sa.insert(PLATFORM_ADDRESS).values(
                            platform="signal", native_id=f"also-{each}", use="room", room_id=each))
                    await conn.execute(sa.update(ROW_HISTORY).where(
                        h.table_name.in_(FROM_FILE),
                        h.recorded_at > first + timedelta(days=1),
                    ).values(recorded_at=at + timedelta(seconds=took)))

            await write("Kitchen", first, (group,), (room,))
            await write("Garden", later, (), (added,), (room,))
            async with engine.begin() as conn:
                await conn.execute(sa.update(ROOM_TABLE).where(
                    ROOM_TABLE.c.id == room).values(label="Renamed since"))
            await rewind_saved_state(clone, CUT_MS)
            async with engine.connect() as conn:
                assert (await conn.execute(sa.select(
                    ROOM_TABLE.c.id, ROOM_TABLE.c.label))).all() == [(room, "Kitchen")]
                assert list(await conn.scalars(sa.select(UNIT.c.id))) == [group]
                assert set(await conn.scalars(sa.select(RESOURCE.c.id))) == {group, room}
                assert list(await conn.scalars(
                    sa.select(PLATFORM_ADDRESS.c.native_id))) == [f"room-{room}"]
                assert (await conn.execute(sa.select(
                    TOOL_PERMIT.c.resource_id, TOOL_PERMIT.c.tool_server))).all() == [
                        (room, "Kitchen")]
                assert await conn.scalar(sa.select(sa.func.count()).select_from(
                    MANAGED_OPERATION)) == 1
        finally:
            await engine.dispose()


async def test_saved_database_runs_disposable_trials_and_refuses_older_revision(
    clean_pg_url, pg_template, tmp_path,
):
    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        saved_name = make_url(saved_url).database
        assert saved_name is not None
        await _prepare_saved(clean_pg_url, saved_url)

        model = GeneratedModel()
        item = case((say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),), name="saved")
        eval_runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path)

        with evidence_run(tmp_path) as evidence:
            first = await eval_runner.run(item)
            second = await eval_runner.run(item)
            events = read_events(evidence.path)

        assert first.verdict == PASS and second.verdict == PASS
        assert await _db_exists(clean_pg_url, saved_name)
        kinds = [row.get("kind") for row in events]
        assert kinds.count("trial.saved_database") == 2
        trial_revocations = [
            row for row in events
            if row.get("kind") == "revocation.acquired"
            and row.get("acquisition") == "registered_trial"
        ]
        assert len(trial_revocations) == 2
        assert "trial.cut" not in kinds

        # Saved database itself was never modified by either disposable trial.
        check_engine = create_sql_engine(saved_url)
        try:
            async with check_engine.connect() as conn:
                count = await conn.scalar(sa.select(sa.func.count()).select_from(MESSAGES))
        finally:
            await check_engine.dispose()
        assert count == 1

        # Older schema revision fails closed before cloning.
        async with sandbox_database(clean_pg_url, template=pg_template) as older_url:
            older_name = make_url(older_url).database
            assert older_name is not None
            older_engine = create_sql_engine(older_url)
            try:
                async with older_engine.begin() as conn:
                    await conn.execute(sa.text(
                        "UPDATE alembic_version SET version_num = '0001_older_revision'"
                    ))
            finally:
                await older_engine.dispose()

            older_runner = _saved_runner(clean_pg_url, older_name, model, tmp_path)
            with evidence_run(tmp_path / "older"):
                refused = await older_runner.run(item)
            assert refused.verdict == ERROR
            assert refused.error is not None and "does not match head" in refused.error


async def test_saved_database_runs_window_stimulus_end_to_end(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    from types import SimpleNamespace

    with pytest.raises(ValueError, match="--saved-database cannot be combined"):
        await OfflineRun().run(SimpleNamespace(
            saved_database="saved", keep_templates=True,
            reuse_template=None, reuse_cut=None,
        ))

    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        saved_name = make_url(saved_url).database
        assert saved_name is not None
        overlay = await capture_restore_revocations(clean_pg_url)
        at = datetime.fromtimestamp((CUT_MS + 60_000) / 1000, UTC)
        engine = create_sql_engine(saved_url)
        try:
            async with engine.begin() as conn:
                await install_revocations_in(conn, overlay)
                graph_id = "item:019c0000-0000-7000-8000-000000000001"
                await conn.execute(sa.insert(REGISTRY).values(
                    id=graph_id, unit="generated-unit", kind="item",
                    table_name="messages",
                ))
                msg_id = int((await conn.execute(sa.insert(MESSAGES).values(
                    graph_id=graph_id, unit="generated-unit",
                    platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                    origin_room=ROOM[1], sender_id="+852111", sender_name="Miles",
                    person_id="miles_novak", identities=["miles_novak"], ts=CUT_MS + 60_000,
                    platform_message_id="saved-msg-1",
                    lineage=Lineage.of({ROW: (message(f"{ROOM[0]}:{ROOM[1]}"),)}).to_json(),
                    occurred_at=at, asserted_at=at, valid_from=at,
                    created_at=at.isoformat(),
                    body=_FACT, raw_json="{}", is_nora=0,
                ).returning(MESSAGES.c.id))).scalar_one())
        finally:
            await engine.dispose()

        model = _CognitionModel()
        window_stim = Stimulus(
            id="win",
            window=Window(duration=timedelta(minutes=30), item=msg_id, recorded_deliveries=()),
            capture={"fact_ref": "claim"},
        )
        item = case((window_stim,), (), name="saved-window")
        overrides = {
            **_WAKES,
            "cognition.quiet_seconds": 60,
            "cognition.batch_min": 1,
            "dreamer.enabled": True,
            "memory.index.embed": False,
        }
        eval_runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path, overrides=overrides)
        with evidence_run(tmp_path / "win") as evidence:
            trial = await eval_runner.run(item)
            events = read_events(evidence.path)

        assert trial.verdict == PASS, (trial.error, trial.checks)
        assert trial.not_replayed == ("aggregate_crossing", "absence")
        marked_events = [row for row in events if row.get("kind") == "window.marked"]
        assert len(marked_events) == 1
        assert marked_events[0]["not_replayed"] == ["aggregate_crossing", "absence"]
        assert "aggregate_crossing" not in marked_events[0]["counts"]
        assert "absence" not in marked_events[0]["counts"]
        case_results = [row for row in events if row.get("kind") == "case_result"]
        assert case_results[-1]["result"]["not_replayed"] == ["aggregate_crossing", "absence"]
        wakes = [row for row in events if row.get("kind") == "window.wake"]
        assert len(wakes) == 1
        assert wakes[0]["item_count"] == 1
        assert wakes[0]["state"] == "closed"
        settled = [
            row for row in events
            if row.get("kind") == "stimulus.settled" and row.get("stimulus_id") == "win"
        ]
        assert len(settled) == 1
        assert settled[0]["receipt"]["not_replayed"] == ["aggregate_crossing", "absence"]
        assert settled[0]["receipt"]["captures"]["fact_ref"] == model.original_claim

        # A settled window whose wake wrote no captured intention fails immediately (no polling).
        looks, look = [], JourneyGraph._capture_ids

        async def looked(self, conn, kind, cause):
            looks.append(kind)
            return await look(self, conn, kind, cause)

        monkeypatch.setattr(JourneyGraph, "_capture_ids", looked)
        miss_window = Stimulus(
            id="win_miss",
            window=Window(duration=timedelta(minutes=30), item=msg_id, recorded_deliveries=()),
            capture={"reminder": "intention"},
        )
        miss_case = case((miss_window,), (), name="saved-window-capture-miss")
        miss_runner = _saved_runner(
            clean_pg_url, saved_name, GeneratedModel(), tmp_path, overrides=overrides,
        )
        with evidence_run(tmp_path / "win-miss") as miss_ev:
            miss_trial = await miss_runner.run(miss_case)
            miss_events = read_events(miss_ev.path)
        assert miss_trial.verdict == ERROR
        assert miss_trial.error and "graph capture found no canonical row" in miss_trial.error
        assert looks == ["intention"]
        assert any(row.get("kind") == "window.wake" and row.get("state") == "closed"
                   for row in miss_events)


async def test_window_without_saved_database_is_refused_and_early_errors_keep_not_replayed(
    clean_pg_url, tmp_path,
):
    from types import SimpleNamespace

    from evals.receipt import RecordedTrial, _trial_row

    window_case = case((Stimulus(id="win", window=Window(
        duration=timedelta(minutes=5), recorded_deliveries=())),), ())

    # CLI refuses a plan with any window stimulus and no --saved-database before templates.
    class _StubOffline(OfflineRun):
        async def preflight(self, args):
            del args
            return SimpleNamespace(trials=[("journeys_v2", window_case, 1)], plan=None)

    with pytest.raises(ValueError, match="window stimuli require --saved-database"):
        await _StubOffline().run(SimpleNamespace(
            saved_database=None, keep_templates=False,
            reuse_template=None, reuse_cut=None,
        ))

    # Runner without saved_database refuses in prepare_moments and run before touching templates,
    # and the early ERROR Trial + receipt row still carry not_replayed.
    model = GeneratedModel()
    no_saved = _saved_runner(clean_pg_url, "unused", model, tmp_path)
    no_saved.saved_database = None
    await no_saved.prepare_moments(window_case)
    assert no_saved._preparation_error is not None
    assert "saved database" in str(no_saved._preparation_error)
    assert no_saved._prepared_moments is None

    with evidence_run(tmp_path / "early-error") as evidence:
        errored = await no_saved.run(window_case)
        events = read_events(evidence.path)
    assert errored.verdict == ERROR
    assert errored.error is not None and "saved database" in errored.error
    assert errored.not_replayed == ("aggregate_crossing", "absence")
    case_results = [row for row in events if row.get("kind") == "case_result"]
    assert case_results[-1]["result"]["not_replayed"] == ["aggregate_crossing", "absence"]
    row = _trial_row(RecordedTrial("win@1/1", "journeys_v2", window_case, errored))
    assert row["not_replayed"] == ["aggregate_crossing", "absence"]

    # Stopped-judge early return also keeps not_replayed on Trial and receipt.
    no_saved.judge_scope("stopped-scope")
    no_saved._judge_stops["stopped-scope"] = "judge_unavailable:timeout"
    stopped = await no_saved.run(window_case)
    assert stopped.not_replayed == ("aggregate_crossing", "absence")
    stopped_row = _trial_row(RecordedTrial("win@1/2", "journeys_v2", window_case, stopped))
    assert stopped_row["not_replayed"] == ["aggregate_crossing", "absence"]


async def test_saved_database_refreshes_trial_clone_revocations_without_touching_saved_db(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    from nora.infra.sql.graph_revocations import restore_mark_in

    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        saved_name = make_url(saved_url).database
        assert saved_name is not None
        await _prepare_saved(clean_pg_url, saved_url)

        saved_engine = create_sql_engine(saved_url)
        try:
            async with saved_engine.connect() as conn:
                old_digest = await restore_mark_in(conn)
        finally:
            await saved_engine.dispose()
        assert old_digest is not None

        # Advance revocations in the authority AFTER the saved database was built.
        auth_engine = create_sql_engine(clean_pg_url)
        try:
            async with auth_engine.begin() as conn:
                await conn.execute(sa.insert(MESSAGES).values(
                    platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                    sender_id="+852111", sender_name="Miles", ts=CUT_MS + 120_000,
                    hidden_at=CUT_MS + 125_000, body="Hidden after save.",
                    raw_json="{}", is_nora=0,
                ))
        finally:
            await auth_engine.dispose()
        new_overlay = await capture_restore_revocations(clean_pg_url)
        assert new_overlay.digest != old_digest
        assert new_overlay.mark.count >= 1

        model = GeneratedModel()
        item = case((say("ask"),), (check("ask", "outcome", **{"is": "delivered"}),), name="saved")
        eval_runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path)
        with evidence_run(tmp_path / "refresh") as evidence:
            trial = await eval_runner.run(item)
            events = read_events(evidence.path)

        assert trial.verdict == PASS, (trial.error, trial.checks)
        refreshed = [row for row in events if row.get("kind") == "revocation.refreshed"]
        assert len(refreshed) == 1
        assert refreshed[0]["digest"] == new_overlay.digest
        assert refreshed[0]["count"] == new_overlay.mark.count
        assert refreshed[0]["revision"] == new_overlay.mark.revision
        assert "latest" not in refreshed[0]
        assert set(refreshed[0]) <= {
            "event_id", "run_id", "order", "time_ns", "kind", "case_id",
            "trace_id", "span_id", "digest", "revision", "count",
        }
        verified = [
            row for row in events
            if row.get("kind") == "revocation.acquired"
            and row.get("acquisition") == "registered_trial"
        ]
        assert len(verified) == 1

        # The saved database itself keeps its original installed revocation digest untouched.
        check_engine = create_sql_engine(saved_url)
        try:
            async with check_engine.connect() as conn:
                still_old = await restore_mark_in(conn)
        finally:
            await check_engine.dispose()
        assert still_old == old_digest

        # Install failure fails closed as ERROR.
        async def _boom(*_args, **_kwargs):
            raise RuntimeError("install broke")

        monkeypatch.setattr("nora.subject.sandbox_registration.install_revocations_in", _boom)
        with evidence_run(tmp_path / "refresh-fail"):
            failed = await eval_runner.run(item)
        assert failed.verdict == ERROR
        assert failed.error is not None and "trial revocation refresh failed" in failed.error


async def test_saved_database_window_before_presence_collection_runs_on_and_records_not_replayed(
    clean_pg_url, pg_template, tmp_path,
):
    from nora.infra.sql.schema import PRESENCE_STAYS, ROLLUP_BUILD

    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        saved_name = make_url(saved_url).database
        assert saved_name is not None
        overlay = await capture_restore_revocations(clean_pg_url)
        msg_ts = CUT_MS + 60_000
        stay_start = CUT_MS + 120_000
        stay_end = stay_start + 600_000
        engine = create_sql_engine(saved_url)
        try:
            async with engine.begin() as conn:
                await install_revocations_in(conn, overlay)
                await conn.execute(sa.insert(REGISTRY).values([
                    {"id": "msg:pre-coll", "unit": "generated-unit", "kind": "item",
                     "table_name": "messages"},
                    {"id": "agg:stay:pre-coll", "unit": "generated-unit", "kind": "aggregate",
                     "table_name": "presence_stays"},
                ]))
                msg_at = datetime.fromtimestamp(msg_ts / 1000, UTC)
                await conn.execute(sa.insert(MESSAGES).values(
                    graph_id="msg:pre-coll", unit="generated-unit",
                    platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                    origin_room=ROOM[1], sender_id="+852111", sender_name="Miles",
                    person_id="miles_novak", identities=["miles_novak"], ts=msg_ts,
                    platform_message_id="pre-coll-msg",
                    lineage=Lineage.of({ROW: (message(f"{ROOM[0]}:{ROOM[1]}"),)}).to_json(),
                    occurred_at=msg_at, asserted_at=msg_at, valid_from=msg_at,
                    created_at=msg_at.isoformat(),
                    body=_FACT, raw_json="{}", is_nora=0,
                ))
                build_id = int(await conn.scalar(sa.insert(ROLLUP_BUILD).values(
                    code_version="t", params_sha256="p", status="current",
                    through_ms=stay_end + 60_000,
                ).returning(ROLLUP_BUILD.c.id)))
                await conn.execute(sa.insert(PRESENCE_STAYS).values(
                    subject_id="miles_novak", person_id="miles_novak", circle_id="circle-pre",
                    started_ts=stay_start, ended_ts=stay_end, lat=22.3, lng=114.2,
                    radius_m=30.0, fix_count=3, build_id=build_id,
                    build_lineage=[["presence", "miles_novak", None]],
                    unit="generated-unit", graph_id="agg:stay:pre-coll", kind="aggregate",
                    basis="computed", state="live", writer="SqlMobilityStore",
                    exposure="location", identities=["miles_novak"],
                    occurred_at=datetime.fromtimestamp(stay_start / 1000, UTC),
                    asserted_at=datetime.fromtimestamp(stay_end / 1000, UTC),
                ))
        finally:
            await engine.dispose()

        model = _CognitionModel()
        item = case(
            (Stimulus(id="win", window=Window(
                duration=timedelta(minutes=20), recorded_deliveries=())),),
            (),
            name="saved-window-pre-presence",
        )
        overrides = {
            **_WAKES, "cognition.quiet_seconds": 60, "cognition.batch_min": 1,
            "dreamer.enabled": True,
        }
        eval_runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path, overrides=overrides)
        with evidence_run(tmp_path / "pre-coll-win") as evidence:
            trial = await eval_runner.run(item)
            events = read_events(evidence.path)

        assert trial.verdict == PASS, (trial.error, trial.checks)
        expected_skipped = ("aggregate_crossing", "absence", "presence_event")
        assert trial.not_replayed == expected_skipped
        marked = [row for row in events if row.get("kind") == "window.marked"]
        assert len(marked) == 1
        assert marked[0]["counts"]["presence_event"] == 0
        assert marked[0]["not_replayed"] == list(expected_skipped)
        case_results = [row for row in events if row.get("kind") == "case_result"]
        assert case_results[-1]["result"]["not_replayed"] == list(expected_skipped)


async def test_saved_database_window_keeps_presence_not_replayed_on_later_circle_error(
    clean_pg_url, pg_template, tmp_path,
):
    from evals.receipt import RecordedTrial, _trial_row
    from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
    from nora.infra.sql.schema import PRESENCE_STAYS, ROLLUP_BUILD, SOURCE_HEALTH

    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        saved_name = make_url(saved_url).database
        assert saved_name is not None
        overlay = await capture_restore_revocations(clean_pg_url)
        stay_start = CUT_MS + 120_000
        stay_end = stay_start + 600_000
        poll_at = datetime.fromtimestamp(stay_start / 1000, UTC)
        engine = create_sql_engine(saved_url)
        try:
            async with engine.begin() as conn:
                await install_revocations_in(conn, overlay)
                await conn.execute(sa.insert(REGISTRY).values([
                    {"id": "agg:stay:pre", "unit": "generated-unit", "kind": "aggregate",
                     "table_name": "presence_stays"},
                    {"id": "agg:stay:live", "unit": "generated-unit", "kind": "aggregate",
                     "table_name": "presence_stays"},
                ]))
                build_id = int(await conn.scalar(sa.insert(ROLLUP_BUILD).values(
                    code_version="t", params_sha256="p", status="current",
                    through_ms=stay_end + 60_000,
                ).returning(ROLLUP_BUILD.c.id)))
                # First subject's circle has no collection (skipped); second's circle is
                # collecting but lacks dwell fixes so marking raises EvidenceError.
                await conn.execute(sa.insert(PRESENCE_STAYS).values([
                    {
                        "subject_id": "aaa_pre", "person_id": "aaa_pre",
                        "circle_id": "circle-pre", "started_ts": stay_start,
                        "ended_ts": stay_end, "lat": 22.3, "lng": 114.2, "radius_m": 30.0,
                        "fix_count": 3, "build_id": build_id,
                        "build_lineage": [["presence", "aaa_pre", None]],
                        "unit": "generated-unit", "graph_id": "agg:stay:pre",
                        "kind": "aggregate", "basis": "computed", "state": "live",
                        "writer": "SqlMobilityStore", "exposure": "location",
                        "identities": ["aaa_pre"],
                        "occurred_at": poll_at,
                        "asserted_at": datetime.fromtimestamp(stay_end / 1000, UTC),
                    },
                    {
                        "subject_id": "miles_novak", "person_id": "miles_novak",
                        "circle_id": "circle-live", "started_ts": stay_start,
                        "ended_ts": stay_end, "lat": 22.3, "lng": 114.2, "radius_m": 30.0,
                        "fix_count": 3, "build_id": build_id,
                        "build_lineage": [["presence", "miles_novak", None]],
                        "unit": "generated-unit", "graph_id": "agg:stay:live",
                        "kind": "aggregate", "basis": "computed", "state": "live",
                        "writer": "SqlMobilityStore", "exposure": "location",
                        "identities": ["miles_novak"],
                        "occurred_at": poll_at,
                        "asserted_at": datetime.fromtimestamp(stay_end / 1000, UTC),
                    },
                ]))
                await conn.execute(sa.insert(SOURCE_HEALTH).values(
                    source="presence", scope="circle-live", event="poll", outcome="ok",
                    at_ms=stay_start, recorded_at=poll_at,
                    units=["generated-unit"],
                ))
                await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
                    circle_id="circle-live", person_id="miles_novak", state="live",
                    at_ms=stay_start, recorded_at=poll_at,
                ))
        finally:
            await engine.dispose()

        model = _CognitionModel()
        item = case(
            (Stimulus(id="win", window=Window(
                duration=timedelta(minutes=20), recorded_deliveries=())),),
            (),
            name="saved-window-mid-error",
        )
        eval_runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path, overrides=_WAKES)
        with evidence_run(tmp_path / "mid-error-win") as evidence:
            trial = await eval_runner.run(item)
            events = read_events(evidence.path)

        expected_skipped = ("aggregate_crossing", "absence", "presence_event")
        assert trial.verdict == ERROR
        assert trial.error is not None and "missing dwell fix" in trial.error
        assert trial.not_replayed == expected_skipped
        case_results = [row for row in events if row.get("kind") == "case_result"]
        assert case_results[-1]["result"]["not_replayed"] == list(expected_skipped)
        row = _trial_row(RecordedTrial("win@1/1", "journeys_v2", item, trial))
        assert row["not_replayed"] == list(expected_skipped)


async def test_saved_rewind_still_refuses_an_unhandled_foreign_key(clean_pg_url, pg_template):
    async with sandbox_database(clean_pg_url, template=pg_template) as clone:
        engine = create_sql_engine(clone)
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.text(
                    "CREATE TABLE generated_probe (document_id uuid REFERENCES documents(id))"))
                await conn.execute(sa.insert(DOCUMENTS).values(
                    id=uuid4(), platform=ROOM[0], conversation_id=ROOM[1], created_by="fixture",
                    recorded_at=datetime.fromtimestamp(CUT_MS / 1000 + 1, UTC)))
                await conn.execute(sa.text("INSERT INTO generated_probe SELECT id FROM documents"))
            with pytest.raises(EvidenceError, match=r"trial FK gate: .*generated_probe"):
                await rewind_saved_state(clone, CUT_MS)
        finally:
            await engine.dispose()


async def test_called_follow_up_uses_bridge_without_racing_the_window(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    from nora.app.proactive_poller import ProactivePoller
    from nora.app.wake_poller import WakePoller

    started = []

    async def competing_loop(poller):
        started.append(type(poller).__name__)

    for poller in (WakePoller, ProactivePoller):
        monkeypatch.setattr(poller, "run", competing_loop)
    async with sandbox_database(clean_pg_url, template=pg_template) as saved:
        await _prepare_saved(clean_pg_url, saved)
        runner = _saved_runner(
            clean_pg_url, make_url(saved).database, GeneratedModel(), tmp_path,
            overrides={**_WAKES, "heartbeat.enabled": True},
        )
        window = Stimulus("agreement", window=Window(
            duration=timedelta(seconds=30), recorded_deliveries=()))
        item = case((window, say("follow_up")),
                    (check("follow_up", "outcome", **{"is": "delivered"}),))
        with evidence_run(tmp_path):
            trial = await runner.run(item)
        assert trial.verdict == PASS, trial.error
        assert not started
