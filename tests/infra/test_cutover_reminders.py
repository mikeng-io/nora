"""Production's reminders settled on the open intentions of one generated database."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest
import sqlalchemy as sa

from nora.domain.reminders import PROACTIVE_KIND, Reminder, Series, occurrence_at
from nora.domain.ticks import due_tick_of_at
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    FORGET_REQUEST,
    GRAPH_STIMULUS,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.reminders import SqlReminderStore
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory.adapters.cutover_reminders import settle_reminders
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.legacy_agenda import insert_agenda_intention
from nora.memory.domain.cutover_reminder import (
    Place,
    ReminderQuestion,
    ReminderRulings,
    reminder_trigger,
)
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.time_trigger import decode_time_trigger
from tests.unit.test_cutover_reminder_plan import ANCHOR, HERE, HOUR, RULE, STOP, daily, reminder

PLACES = {("signal", "room-a"): HERE}
ONCE, SERIES, NEW, CANCELLED, IDEA = 1, 2, 3, 4, 5


async def _intend(engine, name: str, row: Reminder) -> str:
    graph_id = f"intention:{name}"
    async with engine.begin() as conn:
        await insert_agenda_intention(conn, graph_id, {
            "unit": HERE.unit, "origin_room": HERE.room, "lineage": {}, "identities": ["person-a"],
            "owner": "nora", "owed_to": "person-a", "asserted_at": row.created_at,
            "done_when_form": "act_event", "done_when": {"own_delivery": True},
            "delivery_mode": "choose_moment", "trigger": reminder_trigger(row),
        }, text=f"Generated {name}", writer="Admission")
    return graph_id


@pytest.fixture
async def engine(pg_url):
    pg_engine = create_sql_engine(pg_url)
    store = SqlReminderStore(pg_engine)
    cancelled = replace(
        reminder(CANCELLED, due=STOP + 4 * HOUR, state="cancelled"), fired_at=STOP - HOUR,
    )
    for row in (
        reminder(ONCE), daily(5, SERIES), reminder(NEW, due=STOP + 2 * HOUR), cancelled,
        reminder(IDEA, due=STOP + 3 * HOUR, kind=PROACTIVE_KIND, payload={}),
    ):
        await store.create(row)
    await _intend(pg_engine, "once", reminder(ONCE))
    await _intend(pg_engine, "series", daily(0))
    await _intend(pg_engine, "cancelled", cancelled)
    await _intend(pg_engine, "stray", reminder(due=STOP + 9 * HOUR))
    yield pg_engine
    await pg_engine.dispose()


async def _settle(engine, **options):
    return await settle_reminders(
        engine, **{"stop": STOP, "places": PLACES, "person": lambda p: p, **options},
    )


async def _intentions(engine) -> dict[str, sa.RowMapping]:
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.select(INTENTION))).mappings()
        return {row["id"]: row for row in rows}


async def _speaks(engine, until) -> list[tuple[str, object]]:
    """What the release's own clock makes due by `until`."""
    await SqlDueSchedules(engine).publish_due(due_tick_of_at(until))
    s = GRAPH_STIMULUS.c
    async with engine.connect() as conn:
        return [tuple(row) for row in await conn.execute(sa.select(
            s.graph_id, s.eligible_at,
        ).where(s.kind == "intention_due").order_by(s.eligible_at, s.graph_id))]


async def test_exactly_the_promises_of_production_speak(engine) -> None:
    report = await _settle(engine)
    assert (report.kept, report.revised, report.created) == (1, 1, 1)
    assert (report.ended, report.silenced, report.proactive) == (1, 1, 1)
    assert report.questions == ()

    rows = await _intentions(engine)
    follow = {row["replaces"]: row for row in rows.values() if row["replaces"]}
    [created] = [
        r for r in rows.values() if r["writer"] == "cutover_reminders" and not r["replaces"]
    ]
    series, silent = follow["intention:series"], follow["intention:stray"]
    assert rows["intention:once"]["state"] == "open"
    assert rows["intention:series"]["state"] == rows["intention:stray"]["state"] == "superseded"
    assert (silent["state"], silent["delivery_mode"], silent["trigger"]) == (
        "open", "when_it_comes_up", None,
    )
    cancelled = rows["intention:cancelled"]
    assert (cancelled["state"], cancelled["ending"], cancelled["ended_at"]) == (
        "ended", "dropped", STOP - HOUR,
    )
    due = await _speaks(engine, STOP + timedelta(days=1, hours=2))
    assert due == sorted([
        ("intention:once", STOP + HOUR), (series["id"], daily(5).due_at),
        (created["id"], STOP + 2 * HOUR), (series["id"], daily(6).due_at),
    ], key=lambda row: (row[1], row[0]))


async def test_a_revision_keeps_its_ground_and_the_earlier_wording(engine) -> None:
    await _settle(engine)
    rows = await _intentions(engine)
    [series] = [r for r in rows.values() if r["replaces"] == "intention:series"]
    async with engine.connect() as conn:
        ground = (await conn.scalars(sa.select(CLAIM.c.content["text"].astext).join(
            EDGE, EDGE.c.dst_id == CLAIM.c.id,
        ).where(EDGE.c.src_id == series["id"], EDGE.c.type == "rests_on"))).all()
        earlier = (await conn.scalars(sa.select(
            ROW_HISTORY.c.image["trigger"]["at"].astext,
        ).where(
            ROW_HISTORY.c.table_name == "intention",
            ROW_HISTORY.c.row_key["id"].astext == "intention:series",
        ))).all()
    assert ground == ["Generated series"]
    assert reminder_trigger(daily(0))["at"] in earlier
    assert decode_time_trigger(rows["intention:series"]["trigger"]).at == daily(0).due_at


async def test_one_due_by_the_stop_speaks_only_when_ruled_so(engine) -> None:
    late = reminder(9, due=STOP - HOUR)
    await SqlReminderStore(engine).create(late)
    held = await _intend(engine, "late", late)
    # The finished copy's clock had already made it due.
    await _speaks(engine, STOP - HOUR)
    question = ReminderQuestion("due", str(UUID(int=9)))

    report = await _settle(engine, rulings=ReminderRulings(due={question.reminder: "send"}))
    assert (report.questions, report.unruled) == ((question,), ())
    [revised] = [r for r in (await _intentions(engine)).values() if r["replaces"] == held]
    assert (revised["id"], STOP - HOUR) in await _speaks(engine, STOP)


async def test_a_series_ruled_to_send_days_late_speaks_once_and_goes_on(engine) -> None:
    anchor = ANCHOR + 2 * HOUR
    series = Series(UUID(int=901), anchor, 2, RULE)
    late = reminder(10, due=occurrence_at(anchor=anchor, rule=RULE, index=2), series=series)
    await SqlReminderStore(engine).create(late)
    await _intend(engine, "late-series", replace(
        late, due_at=anchor, series=replace(series, occurrence=0),
    ))
    await _settle(engine, rulings=ReminderRulings(due={str(late.id): "send"}))
    assert [at for _, at in await _speaks(engine, STOP)] == [late.due_at]
    rows = await _intentions(engine)
    [going_on] = [r for r in rows.values() if r["replaces"] == "intention:late-series"]
    assert decode_time_trigger(going_on["trigger"]).at == STOP + 3 * HOUR


async def test_without_a_ruling_one_due_by_the_stop_stays_silent(engine) -> None:
    late = reminder(9, due=STOP - HOUR)
    await SqlReminderStore(engine).create(late)
    await _intend(engine, "late", late)
    report = await _settle(engine)
    assert [q.question for q in report.unruled] == ["due"]
    assert await _speaks(engine, STOP) == []


@pytest.mark.parametrize("how", ["deleted", "forgotten"])
async def test_a_withdrawn_promise_is_not_made_again_without_a_ruling(engine, how) -> None:
    graph = SqlCognitiveGraph(engine)
    if how == "deleted":
        await graph.tombstone(
            INTENTION, row_id="intention:once", unit=HERE.unit, content_hash="generated",
        )
    else:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(
                id="item:forget", unit=HERE.unit, kind="item", table_name="forget_request",
            ))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                author="person-a", targets=["intention:once"], delete_now=False,
                graph_id="item:forget", unit=HERE.unit, asserted_at=STOP, writer="MemoryIntake",
            ))
    question = ReminderQuestion("withdrawn", str(UUID(int=ONCE)))
    report = await _settle(engine)
    assert (report.unruled, report.kept, report.created) == ((question,), 0, 1)
    if how == "forgotten":
        # Hidden, it kept its schedule; ended, it can't speak if it is ever shown again.
        assert (await _intentions(engine))["intention:once"]["state"] == "ended"
    spoken = await _speaks(engine, STOP + 2 * HOUR)
    assert [at for _, at in spoken] == [STOP + HOUR, STOP + 2 * HOUR], "only the series and the new"


async def test_a_room_of_another_unit_is_not_matched_and_an_unknown_one_is_listed(engine) -> None:
    other = Place("unit-b", HERE.room)
    report = await _settle(engine, places={("signal", "room-a"): other})
    assert (report.kept, report.created, report.silenced) == (0, 3, 4)
    report_rows = await _intentions(engine)
    assert {r["unit"] for r in report_rows.values() if r["state"] == "open"
            and r["delivery_mode"] == "choose_moment"} == {"unit-b"}


async def test_a_promise_to_someone_since_merged_finds_the_intention_to_them(engine) -> None:
    early = reminder(9, due=STOP + 5 * HOUR, person="person-before")
    await SqlReminderStore(engine).create(early)
    held = await _intend(engine, "merged", replace(early, requester_person_id="person-a"))
    merged = {"person-before": "person-a"}
    report = await _settle(engine, person=lambda who: merged.get(who, who))
    assert (report.kept, report.created) == (2, 1)
    assert (held, STOP + 5 * HOUR) in await _speaks(engine, STOP + 5 * HOUR)


async def test_a_refused_ruling_changes_nothing(engine) -> None:
    before = await _intentions(engine)
    with pytest.raises(GraphImportError):
        await _settle(engine, rulings=ReminderRulings(due={str(UUID(int=77)): "send"}))
    assert await _intentions(engine) == before


async def test_a_second_run_is_refused_and_changes_nothing(engine) -> None:
    """Each run starts from a fresh restore; a settled database can't be told from a new one."""
    await _settle(engine)
    before = await _intentions(engine)
    with pytest.raises(GraphImportError) as refused:
        await _settle(engine)
    assert refused.value.code == "reminders_settled"
    assert await _intentions(engine) == before
