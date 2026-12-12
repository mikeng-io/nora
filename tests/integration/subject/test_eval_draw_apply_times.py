"""A trial draw records its sandbox's apply times once, as run evidence."""

from datetime import UTC, datetime

import pytest

from evals.outcome import PASS
from nora.infra.sql import create_sql_engine
from nora.infra.sql.schema import ROW_HISTORY
from nora.subject.eval_evidence import read_events
from nora.subject.sandbox_apply_time import APPLY_TIME_TABLES
from tests.integration.subject.eval_runner_support import CUT_MS, evidence_run
from tests.integration.subject.test_eval_index_restore import (
    _credentials,  # noqa: F401 - the trial's model gateway credential, autouse
    _cut_before_registration,
    _search_trial,
)

#: The trial restores a registered template, as the module it borrows from does.
pytestmark = pytest.mark.fresh_database


async def test_a_trial_draw_records_the_sandbox_apply_times_once(
    clean_pg_url, pg_template, tmp_path,
):
    await _cut_before_registration(clean_pg_url, tmp_path, embed_pointers=True)
    captured = datetime.fromtimestamp((CUT_MS - 500) / 1000, UTC)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            for op, at in (("backfill", datetime(1970, 1, 1, tzinfo=UTC)), ("insert", captured)):
                await conn.execute(ROW_HISTORY.insert().values(
                    table_name="media_objects", row_key={"sha256": f"generated-{op}"}, op=op,
                    image={"sha256": f"generated-{op}", "media_type": "image/png", "size": 8,
                           "source": "inbound", "title": "", "description": "", "content": "",
                           "describe_model": None, "provenance": {}, "created_at_ms": 1},
                    recorded_at=at,
                ))
    finally:
        await engine.dispose()
    run, row, _ = _search_trial(clean_pg_url, pg_template, tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(row)
        events = read_events(evidence.path)

    assert trial.verdict == PASS, trial
    recorded, = [event["tables"] for event in events if event["kind"] == "apply_times"]
    assert set(recorded) == set(APPLY_TIME_TABLES)
    assert recorded["media_objects"] == {"status": "ok", "apply_time": captured.isoformat()}
    assert recorded["rollup_outing"] == {"status": "unknown", "cause": "no_captured_version"}
