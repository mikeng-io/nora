"""A window's trial copy saved as a replay checkpoint, and later cases started from it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from evals.case import Anchor, Stimulus, Window
from evals.checkpoint import checkpoint_database, read_checkpoint
from evals.outcome import ERROR, PASS
from evals.receipt import RecordedTrial, _trial_row
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import CLAIM, REGISTRY
from nora.infra.sql.graph_revocations import capture_restore_revocations, install_revocations_in
from nora.infra.sql.schema import MESSAGES
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.sandbox import _maintenance, _sibling, sandbox_database
from tests.integration.subject.eval_runner_support import CUT_MS, ROOM, case, check, evidence_run
from tests.integration.subject.test_eval_journey_runner import _FACT, _WAKES, _CognitionModel
from tests.integration.subject.test_eval_saved_database import _saved_runner

pytestmark = pytest.mark.fresh_database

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
    window = Window(until_ms=_UNTIL_MS, item=item)
    return case((Stimulus("prefix", window=window, capture={"fact_ref": "claim"},
                          checkpoint=name),), (), name="generated-prefix")


def _follower(name: str, anchor_ms: int = _UNTIL_MS):
    window = Stimulus("after", window=Window(duration=timedelta(minutes=5)))
    return replace(case((window,), (), name="generated-after"), from_checkpoint=name,
                   anchor=Anchor(ROOM[0], ROOM[1], anchor_ms))


def _runner(clean_pg_url, saved_name, model, tmp_path, build):
    runner = _saved_runner(clean_pg_url, saved_name, model, tmp_path, overrides=_OVERRIDES)
    runner.build_sha = build
    return runner


async def _scalar(url: str, statement: sa.Executable) -> object:
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            return await conn.scalar(statement)
    finally:
        await engine.dispose()


async def test_window_saves_its_trial_copy_as_a_checkpoint_and_a_resave_replaces_it(
    clean_pg_url, saved, name, tmp_path,
):
    saved_name, item = saved
    model = _CognitionModel()
    runner = _runner(clean_pg_url, saved_name, model, tmp_path, "generated-build-a")
    with evidence_run(tmp_path / "first"):
        assert (await runner.run(_prefix(name, item))).verdict == PASS

    point = await read_checkpoint(clean_pg_url, name)
    assert (point.build, point.case, point.until_ms) == (
        "generated-build-a", "generated-prefix", _UNTIL_MS)
    assert point.instant_ms >= _UNTIL_MS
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

    with evidence_run(tmp_path / "second"):
        assert (await runner.run(_prefix(name, item))).verdict == PASS
    assert await _scalar(copy, sa.text("SELECT to_regclass('generated_marker')")) is None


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
                "instant_ms": point.instant_ms}
    assert trial.checkpoint == recorded
    row = _trial_row(RecordedTrial("after@1/1", "generated", _follower(name), trial))
    assert row["checkpoint"] == recorded
    cloned, = (row for row in events if row["kind"] == "trial.saved_database")
    assert cloned["database"] == checkpoint_database(name)
    started, = (row for row in events
                if row["kind"] == "stimulus.started" and row.get("stimulus_id") == "after")
    assert started["at_ms"] >= point.instant_ms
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
        check("prefix", "graph", intentions={"cites_items": [item], "states": ["open"]}),))
    with evidence_run(tmp_path / "run"):
        assert (await runner.run(failing)).verdict != PASS
    with pytest.raises(EvidenceError, match="not found"):
        await read_checkpoint(clean_pg_url, name)
