"""A place written before its graph registration still reaches a past-clock wake as held then."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.app.graph_replay import GraphReplay
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, PRESENCE_STAYS
from nora.memory.adapters.register_stored import register_rows
from nora.persons import Life360Membership
from tests.infra.test_clock_projection import _at, _held_since
from tests.infra.test_presence_places_read import _ms, build
from tests.infra.test_replay_receipt import ScriptedReplay, receipts
from tests.infra.test_retrieval_scope import PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

LINEAGE = [["presence", PERSON, None]]


async def _unregistered_place(conn, built: int, label: str, last, lat: float = 1.0) -> int:
    """A home as the rollup writer stores it: its own values, no graph placement yet."""
    return await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
        subject_id=PERSON, circle_id="generated-circle", lat=lat, lng=2.0, radius_m=50.0,
        source_kind="home", label=label, place_confidence=0.9,
        first_seen_ts=_ms(last - timedelta(days=60)), last_seen_ts=_ms(last),
        build_id=built, build_lineage=LINEAGE,
    ).returning(PRESENCE_DERIVED_PLACES.c.id))


@pytest.mark.fresh_database
async def test_a_place_registered_after_the_clock_reaches_the_wake_as_held_then(scenario):
    clock = _at(11, 31)
    held_end = clock - timedelta(hours=4)
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),))
    built = await build(scenario)
    async with scenario.engine.begin() as conn:
        home = await _unregistered_place(conn, built, "Generated held home", held_end)
        at_home = await conn.scalar(sa.insert(PRESENCE_STAYS).values(
            subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
            started_ts=_ms(held_end - timedelta(hours=8)), ended_ts=_ms(held_end),
            lat=1.0, lng=2.0, radius_m=5.0, fix_count=9, place_id=home, build_id=built,
            build_lineage=LINEAGE,
        ).returning(PRESENCE_STAYS.c.id))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await _unregistered_place(
            conn, built, "Generated unheld home", held_end - timedelta(hours=1), lat=1.5,
        )
    await _held_since(scenario, held_end, ("presence_derived_places", home),
                      ("presence_stays", at_home))
    await register_rows(scenario.engine, policy=scenario.policy, persons=scenario.persons)
    await scenario.item("early-look", "Generated early observation", at=_at(8, 2))
    model = ScriptedReplay(scenario, [([], 5)])
    await bootstrap_ready(scenario.engine)

    report = await GraphReplay(receipts(scenario), 1).run(UNIT, clock, model)

    assert not report.failed, report
    prompt = json.dumps(model.models[0].seen, default=str)
    related = prompt.partition("<related")[2].partition("</related>")[0]
    assert related.count('\\"kind\\": \\"place\\"') == 1, related
    assert "Generated held home" in related and "Generated unheld home" not in related, related
    assert '\\"place_kind\\": \\"home\\"' in related, related
