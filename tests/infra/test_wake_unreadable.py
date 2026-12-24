"""A wake closes what its reading scope may not see, and shows the rest of what names it."""

import logging
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.app.wake_poller import WakePoller
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PLAY, ROW, SOCIAL, Lineage, LineageEntry, LiveRoom
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import MESSAGES
from nora.memory import WakeClaim, WakeClosed, WakeInput, wire
from nora.memory.domain.pass_declarations import declaration
from nora.obs.metrics import Metrics
from tests.infra.test_pass_anchors import SCOPE, pointers, reader
from tests.infra.test_proactive_claims import DUE, claim_rows
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, ORIGIN, claim_store
from tests.infra.test_wake_gatherings import _taken_back_stay
from tests.infra.test_wake_pass import tick
from tests.infra.test_wake_runner import WakeModel, _block, _stored_message, observation, runner

_CLOSED_ELSEWHERE = {
    "words in a direct room": ({}, {"room": DM, "dm": True, "person": OTHER}),
    "words in a room the unit left": ({}, {"room": "left-room"}),
    "a player outside the audience": ({"lineage": (PLAY, "former-member")}, {}),
    "an author who opted out": ({"lineage": (SOCIAL, OTHER)}, {}),
}


async def _dropped(scenario, name, plan, words):
    """An intention of the shared room, dropped on `words`."""
    if entry := plan.get("lineage"):
        plan = {"lineage": Lineage.of({ROW: (LineageEntry(*entry),)}).to_json()}
    await intention(
        scenario, name, origin_room=ORIGIN, content=f"Generated plan {name}.",
        delivery_mode="choose_moment",
        trigger={"kind": "time", "at": DUE.isoformat(), "zone": "UTC"}, **plan,
    )
    witness = f"words-{name}"
    await scenario.item(witness, "Generated: never mind.", **words)
    async with scenario.engine.begin() as conn:
        row = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id == name))).mappings().one()
        said = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.graph_id == witness))).mappings().one()
        await scenario.graph.end_intention_in(
            conn, row, "dropped", witness_id=witness, witness_at=AT, witness_scope=said,
            witness_source="messages",
        )


async def _verify(scenario, now):
    await wire.intention_verifier(
        scenario.engine, lambda: now, max_poll_gap_seconds=900,
        room_slots=WakeRoomSlots(scenario.policy, slots(scenario)),
    ).run_once()


def _poller(scenario, model, metrics, now):
    return WakePoller(
        claim_store(scenario), runner(scenario, model), metrics, lambda: now,
        config=CognitionConfig(quiet_seconds=1, cooldown_seconds=0, batch_min=1),
    )


@pytest.mark.parametrize("cause", _CLOSED_ELSEWHERE)
async def test_a_dropped_verdict_the_unit_may_not_read_closes_with_its_reason(
    scenario, cause, caplog,
):
    await pointers(scenario)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))
    await _dropped(scenario, "ordinary", {}, {})
    for name in ("elsewhere-1", "elsewhere-2"):
        await _dropped(scenario, name, *_CLOSED_ELSEWHERE[cause])
    # Unrelated to the verdicts: it makes the same read partial.
    await scenario.claim("walk-belief", content={"text": "Generated walking habit"})
    await write_edge(scenario, "walk-belief", "person-here", "about")
    await write_edge(scenario, "walk-belief", await _taken_back_stay(scenario), "cites")
    now = await scenario.now()
    await _verify(scenario, now)
    verdicts = {s.graph_id: s.room for s in await SqlGraphStimuli(scenario.engine).read(UNIT)}
    assert list(verdicts.values()) == [ORIGIN] * 3
    model, metrics = WakeModel([]), Metrics()
    poller = _poller(scenario, model, metrics, now + timedelta(seconds=5))

    with caplog.at_level(logging.WARNING, logger="nora.app.wake_pass"):
        await tick(poller)
        await tick(poller)

    assert [record.getMessage() for record in caplog.records] == [
        "Wake agenda closed as outside its scope 2 of 3 claimed stimuli "
        "(verify:verdict, verify:verdict; read partial)",
    ]
    rows = await claim_rows(scenario)
    assert sorted((r["state"], r["attempts"], r["close_reason"] or "") for r in rows) == [
        ("closed", 0, ""), *[("closed", 0, "outside_reading_scope")] * 2,
    ]
    assert len(model.seen) == 1
    prompt = model.prompt()
    assert "Generated plan ordinary." in _block(prompt, "outcomes_and_corrections")
    assert "elsewhere" not in prompt


async def test_a_wake_of_only_unreadable_input_runs_no_model_and_spends_no_rule(scenario):
    await pointers(scenario)
    await _dropped(scenario, "elsewhere", *_CLOSED_ELSEWHERE["words in a direct room"])
    now = await scenario.now()
    await _verify(scenario, now)
    model = WakeModel([])
    await tick(_poller(scenario, model, Metrics(), now + timedelta(seconds=5)))
    [row] = await claim_rows(scenario)
    assert (row["state"], row["close_reason"], row["trigger_rule"]) == (
        "closed", "outside_reading_scope", None)
    assert model.seen == []


async def test_a_deed_is_shown_without_the_record_its_wake_may_not_read(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "deed-row", "Generated deed.", at=AT)
    await _stored_message(scenario, "readable", "Generated part.", at=AT)
    await scenario.item("private-part", "Generated private part.", room=DM, dm=True, person=OTHER)
    deed = replace(observation("deed-row"), kind="leftovers",
                   dependents=("readable", "private-part"))
    model = WakeModel([])
    wake = WakeClaim(GROUP, (deed,), await scenario.now(), "wake-deed")
    assert await runner(scenario, model).run(wake) == WakeClosed()
    changes = _block(model.prompt(), "changes")
    assert "Generated deed." in changes and "Generated part." in changes
    assert 'records_withheld="1"' in changes
    assert "private-part" not in model.prompt() and "private part" not in model.prompt()


@pytest.mark.parametrize("child", ["revised", "hidden"])
async def test_an_ended_parent_is_shown_with_the_child_as_it_stands_or_not_at_all(scenario, child):
    await pointers(scenario)
    await intention(scenario, "parent", content="Generated parent.", state="ended",
                    ending="dropped", ended_at=AT)
    await intention(scenario, "child", content="Generated first wording.",
                    state="superseded" if child == "revised" else "open",
                    exposure="operator" if child == "hidden" else "internal")
    if child == "revised":
        await intention(scenario, "child-2", content="Generated new wording.", replaces="child")
    asked = GraphStimulus(UNIT, "dependency", "parent", AT, "verify", ROOM, PERSON,
                          dependents=("child",), occurrence="children:child")
    model = WakeModel([])
    wake = WakeClaim(GROUP, (asked,), await scenario.now(), "wake-parent")
    outcome = await runner(scenario, model).run(wake)
    if child == "hidden":
        assert outcome == WakeClosed(unreadable=(asked,)) and model.seen == []
    else:
        assert outcome == WakeClosed()
        assert "Generated new wording." in _block(model.prompt(), "changes")


@pytest.mark.parametrize(("live", "unreadable"), [
    (LiveRoom(frozenset({PERSON})), {"with-former"}),
    (LiveRoom(frozenset({PERSON}), degraded=True), set()),
    (LiveRoom(frozenset(), available=False), set()),
])
async def test_an_uncertain_roster_never_decides_that_a_row_is_unreadable(
    scenario, live, unreadable,
):
    await pointers(scenario)
    played = Lineage.of({ROW: (LineageEntry(PLAY, "former-member"),)}).to_json()
    await scenario.claim("with-former", lineage=played)
    scope = replace(SCOPE, room=replace(SCOPE.room, live=live))
    seeds = await reader(scenario).build(
        declaration("wake"), WakeInput((replace(observation("with-former"), kind="valid_to"),)),
        scope, await scenario.now(),
    )
    assert (seeds.cause, seeds.unreadable) == (None, unreadable)
