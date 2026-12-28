"""A window's trial copy saved as a replay checkpoint, and later cases started from it."""

from __future__ import annotations

import asyncio
import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
import tomli_w
import yaml
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from evals.case import Anchor, Replay, Stimulus, Window, World
from evals.checkpoint import checkpoint_database, read_checkpoint
from evals.outcome import ERROR, FAIL, PASS, UNKNOWN
from evals.plan import SourceCut, plan_main
from evals.receipt import RecordedTrial, _trial_row, unmeasured
from evals.runner_cli import OfflineRun, run_main
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import CLAIM, REGISTRY
from nora.infra.sql.graph_revocations import capture_restore_revocations, install_revocations_in
from nora.infra.sql.schema import MESSAGES
from nora.subject import journey
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.obtain import SemanticClock
from nora.subject.sandbox import _maintenance, _sibling, sandbox_database
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    JUDGE,
    ROOM,
    GeneratedModel,
    case,
    check,
    declared_case,
    evidence_run,
    judged,
)
from tests.integration.subject.eval_runner_support import inputs_for as inputs_for
from tests.integration.subject.eval_runner_support import (
    runner as generated_runner,
)
from tests.integration.subject.test_eval_journey_runner import (
    _FACT,
    _WAKES,
    _CognitionModel,
    _source_message,
)
from tests.integration.subject.test_eval_plan_receipt import _approve_plan, _run_args
from tests.integration.subject.test_eval_saved_database import _saved_runner

_UNTIL_MS = CUT_MS + 30 * 60_000
_OVERRIDES = {**_WAKES, "cognition.quiet_seconds": 60, "cognition.batch_min": 1,
              "dreamer.enabled": True, "memory.index.embed": False}


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


@pytest.fixture
async def name(clean_pg_url):
    """A checkpoint name of this test's own, dropped afterwards: checkpoints outlive trials."""
    generated = f"generated_{uuid4().hex[:12]}"
    yield generated
    admin = create_async_engine(_maintenance(clean_pg_url), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(sa.text(
                f'DROP DATABASE IF EXISTS "{checkpoint_database(generated)}" WITH (FORCE)'))
    finally:
        await admin.dispose()


@pytest.fixture
async def saved(clean_pg_url, pg_template):
    """A saved database holding one generated fact message; yields its name and the item id."""
    async with sandbox_database(clean_pg_url, template=pg_template) as saved_url:
        at = datetime.fromtimestamp((CUT_MS + 60_000) / 1000, UTC)
        graph_id = "item:019c0000-0000-7000-8000-000000000001"
        engine = create_sql_engine(saved_url)
        try:
            async with engine.begin() as conn:
                await install_revocations_in(conn, await capture_restore_revocations(clean_pg_url))
                await conn.execute(sa.insert(REGISTRY).values(
                    id=graph_id, unit="generated-unit", kind="item", table_name="messages"))
                item = int((await conn.execute(sa.insert(MESSAGES).values(
                    graph_id=graph_id, unit="generated-unit",
                    platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                    origin_room=ROOM[1], sender_id="+852111", sender_name="Miles",
                    person_id="miles_novak", identities=["miles_novak"], ts=CUT_MS + 60_000,
                    platform_message_id="saved-msg-1",
                    lineage=Lineage.of({ROW: (message(f"{ROOM[0]}:{ROOM[1]}"),)}).to_json(),
                    occurred_at=at, asserted_at=at, valid_from=at, created_at=at.isoformat(),
                    body=_FACT, raw_json="{}", is_nora=0,
                ).returning(MESSAGES.c.id))).scalar_one())
        finally:
            await engine.dispose()
        yield make_url(saved_url).database, item


def _prefix(name: str, item: int):
    window = Window(until_ms=_UNTIL_MS, item=item, recorded_deliveries=())
    return case((Stimulus("prefix", window=window, capture={"fact_ref": "claim"},
                          checkpoint=name),), (), name="generated-prefix")


def _follower(name: str, anchor_ms: int = _UNTIL_MS):
    window = Stimulus("after", window=Window(
        duration=timedelta(minutes=5), recorded_deliveries=()))
    return replace(case((window,), (), name="generated-after"), from_checkpoint=name,
                   anchor=Anchor(ROOM[0], ROOM[1], anchor_ms))


def _runner(clean_pg_url, saved_name, model, tmp_path, build, *, resave_checkpoints=False):
    runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path, overrides=_OVERRIDES,
                           resave_checkpoints=resave_checkpoints)
    runner.build_sha = build
    return runner


async def _scalar(url: str, statement: sa.Executable) -> object:
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            return await conn.scalar(statement)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("resave", [False, True], ids=["default", "explicit-resave"])
async def test_passing_prefix_saves_first_checkpoint_and_replaces_only_with_opt_in(
    clean_pg_url, saved, name, tmp_path, resave,
):
    saved_name, item = saved
    model = _CognitionModel()
    runner = _runner(clean_pg_url, saved_name, model, tmp_path, "generated-build-a")
    with evidence_run(tmp_path / "first"):
        assert (await runner.run(_prefix(name, item))).verdict == PASS

    point = await read_checkpoint(clean_pg_url, name)
    assert (point.build, point.case, point.until_ms) == (
        "generated-build-a", "generated-prefix", _UNTIL_MS)
    assert point.instant_ms == _UNTIL_MS
    # The copy holds what the trial wrote; the saved database it started from does not.
    copy = _sibling(clean_pg_url, checkpoint_database(name))
    written = sa.select(sa.func.count()).select_from(CLAIM).where(
        CLAIM.c.id == model.original_claim)
    assert await _scalar(copy, written) == 1
    assert await _scalar(_sibling(clean_pg_url, saved_name), written) == 0
    engine = create_sql_engine(copy)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("CREATE TABLE generated_marker ()"))
    finally:
        await engine.dispose()

    second = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build-a",
                     resave_checkpoints=resave)
    with evidence_run(tmp_path / "second") as evidence:
        trial = await second.run(_prefix(name, item))
    assert trial.verdict == PASS, trial.error
    after = await read_checkpoint(clean_pg_url, name)
    marker = await _scalar(copy, sa.text("SELECT to_regclass('generated_marker')"))
    saves = [row for row in read_events(evidence.path) if row["kind"] == "checkpoint.saved"]
    if resave:
        assert marker is None
        assert after.generation and after.generation != point.generation
        assert [row["generation"] for row in saves] == [after.generation]
    else:
        assert marker is not None
        assert after == point
        assert saves == []


async def test_checkpoint_case_starts_from_its_copy_and_instant_and_records_it(
    clean_pg_url, saved, name, tmp_path,
):
    saved_name, item = saved
    prefix = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build-a")
    with evidence_run(tmp_path / "prefix"):
        assert (await prefix.run(_prefix(name, item))).verdict == PASS
    point = await read_checkpoint(clean_pg_url, name)

    # Another build may start from it; the receipt names the checkpoint and its build.
    follower = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build-b")
    with evidence_run(tmp_path / "after") as evidence:
        trial = await follower.run(_follower(name))
        events = read_events(evidence.path)
    assert trial.verdict == PASS, trial.error
    recorded = {"name": name, "build": "generated-build-a", "run": point.run,
                "instant_ms": point.instant_ms, "generation": point.generation}
    assert trial.checkpoint == recorded
    row = _trial_row(RecordedTrial("after@1/1", "generated", _follower(name), trial))
    assert row["checkpoint"] == recorded
    cloned, = (row for row in events if row["kind"] == "trial.saved_database")
    assert cloned["database"] == checkpoint_database(name)
    started, = (row for row in events
                if row["kind"] == "stimulus.started" and row.get("stimulus_id") == "after")
    assert started["at_ms"] == point.instant_ms
    assert started["input"]["since_ms"] == _UNTIL_MS

    # A case anchored anywhere but where the checkpoint's window ended never runs.
    with evidence_run(tmp_path / "gap"):
        gap = await follower.run(_follower(name, anchor_ms=_UNTIL_MS + 60_000))
    assert gap.verdict == ERROR and gap.error is not None and "ends at" in gap.error


async def test_checkpoint_case_without_its_checkpoint_is_an_error(
    clean_pg_url, saved, name, tmp_path,
):
    saved_name, _ = saved
    runner = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build-a")
    with evidence_run(tmp_path / "missing"):
        trial = await runner.run(_follower(name))
    assert trial.verdict == ERROR and trial.error is not None and "not found" in trial.error


async def test_a_prefix_trial_that_does_not_pass_saves_no_checkpoint(
    clean_pg_url, saved, name, tmp_path,
):
    saved_name, item = saved
    runner = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build-a")
    # The generated model writes a claim, never an intention, so this graph check fails.
    failing = replace(_prefix(name, item), expect=(
        check("prefix", "graph", window_claim={"cites_items": [item]}),
        check("prefix", "graph", intentions={"cites_items": [item], "states": ["open"]}),))
    with evidence_run(tmp_path / "run") as evidence:
        assert (await runner.run(failing)).verdict == FAIL
    claim, event = (e for e in read_events(evidence.path) if e["kind"] == "graph.check")
    assert claim["verdict"] == PASS and claim["failed_predicate"] is None
    row, = claim["rows"]
    assert set(row) == {"id"}
    assert (event["stimulus_id"], event["index"], event["predicate"]) == ("prefix", 1, "intentions")
    assert (event["verdict"], event["failed_predicate"], event["rows"]) == (FAIL, "nonempty", [])
    with pytest.raises(EvidenceError, match="not found"):
        await read_checkpoint(clean_pg_url, name)


async def test_window_without_wakes_or_turns_measures_neither_graph_success_nor_failure(
    clean_pg_url, saved, tmp_path,
):
    saved_name, item = saved
    runner = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build")
    quiet = Window(until_ms=CUT_MS + 61_000, recorded_deliveries=())
    short = case((Stimulus("quiet", window=quiet),), (
        check("quiet", "graph", intentions={"cites_items": [item], "states": ["open"]}),
        check("quiet", "graph", no_open_intentions={"cites_items": [item]}),
    ))
    with evidence_run(tmp_path / "run") as evidence:
        trial = await runner.run(short)
    events = [e for e in read_events(evidence.path) if e["kind"] == "graph.check"]
    assert [(e["index"], e["verdict"], e["rows"]) for e in events] == [
        (0, UNKNOWN, []), (1, UNKNOWN, [])]
    assert [row.verdict for row in trial.checks] == [UNKNOWN, UNKNOWN]
    assert trial.verdict == UNKNOWN
    assert unmeasured(trial.unmeasured)
    assert _trial_row(RecordedTrial("test", "generated", short, trial))["validity"] == UNKNOWN


async def test_called_replay_replaces_recorded_pair_and_binds_new_message(
    clean_pg_url, saved, tmp_path,
):
    saved_name, item = saved
    source = await _source_message(clean_pg_url, stamp=CUT_MS + 60_000)
    assert source == item
    url = _sibling(clean_pg_url, saved_name)
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == item).values(
                mentions_json='["generated-self"]', platform_message_id=str(CUT_MS + 60_000)))
            graph_id = "item:019c0000-0000-7000-8000-000000000002"
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit="generated-unit", kind="item", table_name="messages"))
            at = datetime.fromtimestamp((CUT_MS + 65_000) / 1000, UTC)
            reply = await conn.scalar(sa.insert(MESSAGES).values(
                graph_id=graph_id, origin_room=ROOM[1], occurred_at=at, asserted_at=at,
                valid_from=at, created_at=at.isoformat(),
                lineage=Lineage.of({ROW: (message(f"{ROOM[0]}:{ROOM[1]}"),)}).to_json(),
                platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
                sender_id="generated-self", ts=CUT_MS + 65_000, body="Generated old reply.",
                unit="generated-unit", is_nora=1, delivery_status="sent",
            ).returning(MESSAGES.c.id))
    finally:
        await engine.dispose()
    model = _CognitionModel()
    runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path)
    replay = case((
        Stimulus("ask", message=Replay(item, replace_reply=reply)),
    ), (check("ask", "graph", intentions={"cites": "ask", "states": ["open"]}),),
        world=World({}, {}, {}, {}))
    with evidence_run(tmp_path / "run"):
        trial = await runner.run(replay)
    assert trial.verdict == FAIL, trial.error
    assert await _scalar(url, sa.select(sa.func.count()).select_from(MESSAGES)) == 2


@pytest.mark.parametrize(("settings", "mention", "seconds"), [
    ({"batch_min": 1, "quiet_seconds": 60}, False, 150),
    ({"batch_min": 1, "max_age_seconds": 35}, False, 120),
    ({"batch_min": 10, "cue_quiet_seconds": 15}, True, 90),
])
async def test_plan_refuses_before_first_poll_and_accepts_at_the_tick(
    clean_pg_url, saved, inputs_for, capsys, monkeypatch, settings, mention, seconds,
):
    saved_name, item = saved
    if mention:
        engine = create_sql_engine(_sibling(clean_pg_url, saved_name))
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == item).values(
                    mentions_json='["eval-self-signal"]'))
        finally:
            await engine.dispose()
    inputs = inputs_for()
    config = tomllib.loads(inputs.config.read_text())
    config["cognition"] = {**settings, "tick_seconds": 30}
    inputs.config.write_text(tomli_w.dumps(config))
    monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", clean_pg_url)

    async def cut(url):
        return SourceCut(source="generated", alembic_head="test", watermark_ms=CUT_MS)

    async def plan(until):
        scenario = {
            "id": "generated_wake", "version": 1,
            "anchor": {"platform": ROOM[0], "conversation_id": ROOM[1], "before_ms": CUT_MS},
            "stimuli": [{"id": "observe",
                         "window": {"until_ms": until, "recorded_deliveries": []}}],
            "expect": [],
        }
        (inputs.corpora / "generated.yaml").write_text(yaml.safe_dump({
            "schema_version": 1, "corpus": "reflection", "defaults": {"k": 1, "bind": "pass^k"},
            "cases": [scenario],
        }))
        return await asyncio.to_thread(plan_main, [
            scenario["id"], "--source-url", clean_pg_url, "--saved-database", saved_name,
            "--config", str(inputs.config), "--identity", str(inputs.identity),
            "--policy", str(inputs.policy), "--out", str(inputs.plan),
        ], root=inputs.root, corpora=inputs.corpora, lock_path=inputs.lock_path, read_cut=cut)

    # One message at +60s, strictly beyond the configured age, then the next 30s tick.
    first = CUT_MS + seconds * 1000
    assert await plan(first - 1) == 2
    assert f"until_ms must be at least {first}" in capsys.readouterr().err
    assert not inputs.plan.exists()
    assert await plan(first) == 0
    assert inputs.plan.exists()


async def test_called_replay_has_the_configured_turn_budget(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    source = await _source_message(clean_pg_url)
    invocation = 370
    deadlines = []
    turn_budgets = []

    def deadline(seconds):
        timer = asyncio.timeout(seconds)
        deadlines.append((seconds, timer))
        return timer

    # Advance only the harness clock while the real bridge is waiting for a reply.
    harness_time = SimpleNamespace(**(vars(asyncio) | {"timeout": deadline}))
    monkeypatch.setattr(journey, "asyncio", harness_time)
    model = GeneratedModel()

    async def respond(request):
        if not model.requests:
            seconds, timer = deadlines[-1]
            turn_budgets.append(seconds)
            timer.reschedule(timer.when() - invocation)
        return await model(request)

    run = generated_runner(clean_pg_url, pg_template, respond, tmp_path, overrides={
        "llm.timeout_seconds": invocation,
    })
    replay = case((Stimulus("ask", message=Replay(source)),), (
        check("ask", "tools", all=["message_send"]),))
    with evidence_run(tmp_path):
        trial = await run.run(replay)
    assert turn_budgets == [invocation + 60]
    assert trial.verdict == PASS, trial.error


async def test_judge_gets_only_its_visible_named_checkpoint_messages(
    clean_pg_url, saved, name, tmp_path,
):
    saved_name, item = saved
    prefix = _runner(clean_pg_url, saved_name, _CognitionModel(), tmp_path, "generated-build")
    with evidence_run(tmp_path / "prefix"):
        assert (await prefix.run(_prefix(name, item))).verdict == PASS

    engine = create_sql_engine(_sibling(clean_pg_url, checkpoint_database(name)))
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == item).values(
                sender_name="Recorded alias"))
            foreign = "item:019c0000-0000-7000-8000-000000000003"
            await conn.execute(sa.insert(REGISTRY).values(
                id=foreign, unit="another-unit", kind="item", table_name="messages"))
            controls = []
            for offset, changes in enumerate((
                {},  # Visible and named.
                {"hidden_at": CUT_MS}, {"conversation_id": "another-room"},
                {"unit": "another-unit", "graph_id": foreign}, {"platform": "another-platform"},
                {"ts": _UNTIL_MS + 600_000}, {"is_nora": 1, "delivery_status": "failed"},
                {},  # Revoked on the authority after this checkpoint was saved.
                {},  # Visible but never named.
            )):
                values = {
                    "platform": ROOM[0], "conversation_id": ROOM[1], "conversation_type": "group",
                    "sender_id": "+852111", "ts": CUT_MS + offset, "body": "Generated control.",
                }
                stamp = datetime.fromtimestamp(changes.get("ts", values["ts"]) / 1000, UTC)
                values.update(occurred_at=stamp, asserted_at=stamp)
                controls.append(await conn.scalar(sa.insert(MESSAGES).values(
                    **(values | changes)).returning(MESSAGES.c.id)))
    finally:
        await engine.dispose()

    authority = create_sql_engine(clean_pg_url)
    try:
        async with authority.begin() as conn:
            await conn.execute(sa.insert(MESSAGES).values(
                id=controls[-2], platform=ROOM[0], conversation_id=ROOM[1],
                conversation_type="group", sender_id="+852111", ts=CUT_MS, hidden_at=CUT_MS + 1))
    finally:
        await authority.dispose()

    model = _CognitionModel()
    follower = _runner(clean_pg_url, saved_name, model, tmp_path, "generated-build")
    note = f"Who sent messages {item} and {controls[0]}? " + " ".join(
        f"See message {i}." for i in controls[1:-1])
    after = replace(_follower(name), expect=(
        judged("after", note=note), judged("after", note="Check just this window."),
    ))
    with evidence_run(tmp_path / "after"):
        trial = await follower.run(after)
    assert trial.verdict == PASS, trial.error
    named, other = [r["messages"][-1]["content"] for r in model.requests if r["model"] == JUDGE]
    assert named.count(f'id="db:message:{item}" part="facts"') == 1
    assert f"from Miles: {_FACT}" in named
    assert f'id="db:message:{controls[0]}" part="facts"' in named
    assert all(f'id="db:message:{i}"' not in named for i in controls[1:])
    assert f'id="db:message:{item}"' not in other


@pytest.mark.parametrize("stage", ["observe", "before_replay", None])
async def test_overrun_is_an_evidence_error_before_the_called_turn(
    clean_pg_url, saved, tmp_path, monkeypatch, stage,
):
    until = CUT_MS + 30_000
    source = await _source_message(clean_pg_url, stamp=CUT_MS + 60_000)
    item = case((
        Stimulus("window", window=Window(until_ms=until, recorded_deliveries=())),
        Stimulus("ask", message=Replay(source)),
    ), (check("ask", "outcome", **{"is": "delivered"}),))

    class LeakyClock(SemanticClock):
        def advance_to(self, target):
            jump = super().advance_to(target)
            if stage == "observe":
                self.advance(timedelta(milliseconds=1))
            return jump

        def resume(self):
            if stage == "before_replay":
                self.advance(timedelta(milliseconds=1))
            super().resume()

    monkeypatch.setattr("evals.runner.SemanticClock", LeakyClock)
    runner = _saved_runner(clean_pg_url, saved[0], GeneratedModel(), tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await runner.run(item)
        events = read_events(evidence.path)
    leaks = [e for e in events if e["kind"] == "window.overrun"]
    admitted = [e["stimulus_id"] for e in events if e["kind"] == "stimulus.admitted"]
    if stage is None:
        assert trial.verdict == PASS, trial.error
        assert not leaks and admitted == ["ask"]
    else:
        assert trial.verdict == ERROR, trial.error
        leak, = leaks
        assert (leak["stage"], leak["at_ms"], leak["until_ms"]) == (stage, until + 1, until)
        assert not admitted


@pytest.mark.parametrize("stale", ["saved", "checkpoint"])
async def test_stale_replay_source_refuses_the_plan_before_smoke(
    clean_pg_url, pg_template, saved, name, inputs_for, monkeypatch, capsys, stale,
):
    monkeypatch.setenv("NORA_EVAL_REVOCATION_AUTHORITY_URL", clean_pg_url)
    follower = declared_case("dependent")
    follower.update(from_checkpoint=name, stimuli=[{
        "id": "win", "window": {"duration": "5m", "recorded_deliveries": []}}],
                    expect=[])
    inputs = inputs_for(declared_case("first", smoke=True), follower)
    await _approve_plan(inputs, clean_pg_url)
    runner = OfflineRun(
        root=inputs.root, corpora=inputs.corpora, rubrics=inputs.rubrics,
        lock_path=inputs.lock_path, calibration_path=inputs.calibration,
        approvals_path=inputs.approvals)
    checkpoint = checkpoint_database(name)
    async with sandbox_database(clean_pg_url, template=pg_template, name=checkpoint):
        database = saved[0] if stale == "saved" else checkpoint
        engine = create_sql_engine(_sibling(clean_pg_url, database))
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.text("UPDATE alembic_version SET version_num = 'stale'"))
        finally:
            await engine.dispose()
        args = [*_run_args(inputs, clean_pg_url), "--saved-database", saved[0]]
        assert await asyncio.to_thread(run_main, args, offline=runner) == 2
        error = capsys.readouterr().err
        assert database in error and "does not match head" in error
        assert not list(inputs.evidence.glob("run-*"))

        # Also refuse at plan creation when the saved source is already known.
        plan_args = [
            "generated", "--source-url", clean_pg_url, "--saved-database", saved[0],
            "--config", str(inputs.config), "--out", str(inputs.plan),
        ]
        assert await asyncio.to_thread(
            plan_main, plan_args, root=inputs.root, corpora=inputs.corpora,
            lock_path=inputs.lock_path,
        ) == 2
        assert database in capsys.readouterr().err
