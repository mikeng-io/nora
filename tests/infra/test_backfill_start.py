"""A unit's default backfill start: its first window wakes on the first message, not before it."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves imported fixture names.
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.config import AnalyticsConfig
from nora.domain.social_stream import SocialItem
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.subject import backfill_state as state
from nora.subject.backfill import run_start, windows
from nora.subject.window_mark import mark_unit_window
from tests.infra.test_item_registration import (
    _PERSON,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)
from tests.infra.test_window_mark import _SELF, _clear_stimuli, _scope

MIDNIGHT = datetime(2026, 11, 4, tzinfo=UTC)
# The backfill cursor tables are created in the test database.
pytestmark = pytest.mark.fresh_database


async def test_a_first_message_at_utc_midnight_wakes_and_the_day_before_stays_out(
    engine: AsyncEngine,
) -> None:
    reg = _registration(clock=lambda: MIDNIGHT)
    message = replace(_Writer(engine, reg)._message(), body="Morning.",
                      timestamp=int(MIDNIGHT.timestamp() * 1000))
    await SqlRecordStore(engine, registration=reg, self_ids=lambda _p: _SELF).append(
        message=message, person_id=_PERSON)
    social = SocialItemWrites(engine, registration=reg)
    for item_id, at in (("post-day-before", MIDNIGHT - timedelta(hours=12)),
                        ("post-last-instant", MIDNIGHT - timedelta(microseconds=1))):
        await social.insert_item(
            SocialItem("instagram", item_id, "acct", "post", at, expires_at=None,
                       caption="Coffee", alt_text=None, media=()),
            person=_PERSON, origin="poll", seen_at=at)
    await _clear_stimuli(engine)  # the live writers raised theirs; the window raises again
    await state.ensure_state(engine)
    start = await run_start(engine, _UNIT, None)
    (since, until), *_ = windows(start, MIDNIGHT + timedelta(days=2), timedelta(days=1))
    rooms, people = _scope()
    await mark_unit_window(
        engine, unit=_UNIT, since=since, until=until, registration=reg,
        self_ids=lambda _p: _SELF, analytics_cfg=AnalyticsConfig(),
        unit_rooms=rooms, people=people,
    )
    raised = await SqlGraphStimuli(engine).read(_UNIT)
    assert {s.source for s in raised} == {"messages"}
    assert all(s.eligible_at >= MIDNIGHT for s in raised)
