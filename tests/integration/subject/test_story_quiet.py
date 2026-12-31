"""Nora looks at a room of an invented story that went quiet, at the story's own time."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from evals.checkpoint import checkpoint_database
from evals.outcome import PASS
from evals.runner_cli import _offline_reflection_stub
from nora.domain.engagement import QUIET_LOOK
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK, TAG_TRACE
from tests.integration.subject.eval_runner_support import evidence_run
from tests.integration.subject.test_story_play import _cases, _runner, _shown
from tests.integration.subject.test_story_play import _credentials as _credentials
from tests.integration.subject.test_story_play import empty as empty


@pytest.mark.parametrize("on", [True, False], ids=["switch on", "switch off"])
async def test_a_quiet_room_of_a_story_is_looked_at_when_the_story_says_so(
    empty, clean_pg_url, tmp_path, example_config_path, on,
):
    """Two people talk until 10:00:20; a picture at 11:40 is followed by words within the minute."""
    story, (lived, _) = _cases(tmp_path)
    looks = []

    async def model(request):
        asked = await request.json()
        if "Nobody has called you" in _shown(asked):
            looks.append(asked)
        return await _offline_reflection_stub(request)

    runner = _runner(tmp_path, story, clean_pg_url, empty, model, example_config_path,
                     **{"engagement.queue.look_when_quiet": on})
    with evidence_run(tmp_path):
        trial = await runner.run(lived)
    assert trial.verdict == PASS, trial.error
    engine = create_sql_engine(str(sa.make_url(clean_pg_url).set(
        database=checkpoint_database(lived.stimuli[-1].checkpoint),
    ).render_as_string(hide_password=False)))
    try:
        async with engine.connect() as conn:
            work, trace = BRIDGE_WORK.c, TAG_TRACE.c
            rows = (await conn.execute(sa.select(work.payload, work.state, work.result).where(
                work.payload["occasion"].as_string() == QUIET_LOOK).order_by(work.id))).all()
            began = list(await conn.scalars(sa.select(trace.started_at).where(
                trace.occasion == QUIET_LOOK)))
    finally:
        await engine.dispose()
    if not on:
        assert (looks, rows, began) == ([], [], [])
        return
    assert looks and "lunch at the pier?" in _shown(looks[0])
    ran = [row for row in rows if "disposition" in (row.result or {})]
    assert [row.payload["message"]["body"] for row in ran] == ["yes, one o'clock"]
    assert len(rows) == 3 and {row.state for row in rows} == {"done", "intentional_skip"}
    assert len(began) == 1
    clocks = _shown(looks[0]).partition("<clock>")[2][:200]
    assert "10:02" in clocks
