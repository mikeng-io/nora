"""The steps of a matter a person stopped: none is sent and none polls until it is reconsidered."""

# ruff: noqa: F811 - pytest resolves the imported fixtures.

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.api import OperationOutcome
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_STIMULUS,
    INTENTION,
    INTENTION_STOP,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory import PassScope, ReadingRoom, WakeInput
from nora.memory.adapters.delivery_arbitration import SqlDeliveryHistory
from nora.memory.adapters.verify import SqlIntentionVerification
from nora.memory.adapters.watch_results import SqlWatchResults
from tests.infra.test_graph_threads import DM_A, A, B, said_in, scenario, world  # noqa: F401
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_proactive_claims import DUE, publish_due
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_thread_stops import ONCE, _Delivery, _scheduled, _Stops

COMPLETE = OperationOutcome.COMPLETE


async def _due(nora: _Delivery) -> set[str]:
    return {due.intention for due in await nora.claims.due_intentions(DUE)}


async def _in_room(world: Any, key: str, room: str) -> None:
    """Say `key` in another room: its row only, since admission keeps a matter in one."""
    async with world.scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == key).values(
            origin_room=said_in(room)))


async def _tree(world: Any) -> tuple[str, str, str]:
    """A matter owed to A, B's step of it, and a step of that step."""
    matter = await world.intention(ROOM, content="The matter", owed_to=A)
    step = await world.intention(ROOM, content="A step", owed_to=B, serves=[matter],
                                 clock=AT, delivery="choose_moment", trigger=ONCE)
    await publish_due(world.scenario, step)
    return matter, step, await _scheduled(world, content="A step of the step", serves=[step])


async def _ask(world: Any) -> list[sa.RowMapping]:
    engine, graph = world.scenario.engine, world.scenario.graph
    async with SqlIntentionVerification(engine, graph).batch(UNIT) as batch:
        await batch.request_reconsideration(lambda: datetime.now(UTC))
    async with engine.connect() as conn:
        return list((await conn.execute(sa.select(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.kind == "dependency",
            GRAPH_STIMULUS.c.occurrence.startswith("children:"),
        ).order_by(GRAPH_STIMULUS.c.occurrence))).mappings())


async def _keep(world: Any, step: str, **op: Any) -> str:
    key: str = await world.intention(
        ROOM, op="revise", base=step, delivery="choose_moment", trigger=ONCE,
        content="Kept for a reason of its own", **op)
    # The request is stamped by this machine's clock, the revision by the database's.
    async with world.scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == key).values(
            asserted_at=datetime.now(UTC) + timedelta(minutes=1)))
    await publish_due(world.scenario, key)
    return key


async def test_after_a_stop_no_step_at_any_depth_is_sent(world):
    stops, nora = _Stops(world), _Delivery(world)
    matter, step, deep = await _tree(world)
    claimed = [(await nora.claim(key))[1] for key in (step, deep)]
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    assert await _due(nora) == set()
    history = SqlDeliveryHistory(world.scenario.engine)
    for key, act in zip((step, deep), claimed, strict=True):
        evidence = await history.read(UNIT, key, {f"signal:{ROOM}"})
        assert (evidence.current, evidence.stopped) == (False, True)
        assert await nora.send(act) is False
    assert nora.sent == []
    # Code dropped nothing: whether a step has a reason of its own is Nora's to say.
    assert [(await stops.held(key))[0][0] for key in (step, deep)] == ["open", "open"]


async def test_a_step_of_a_step_that_was_reserved_first_goes_out(world):
    stops, nora = _Stops(world), _Delivery(world)
    matter, _, deep = await _tree(world)
    _, act = await nora.claim(deep)
    assert await nora.acts.reserve(act)
    assert await stops.refused(A, matter) == "being_delivered"


@pytest.mark.parametrize("sent_first", [True, False])
async def test_a_step_in_another_room_is_never_told_of(world, sent_first):
    stops, nora = _Stops(world), _Delivery(world)
    matter = await world.intention(ROOM, content="The matter", owed_to=A)
    step = await _scheduled(world, serves=[matter])
    await _in_room(world, step, DM_A)
    _, act = await nora.claim(step)
    if sent_first:
        assert await nora.acts.reserve(act)
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    if not sent_first:
        assert await nora.send(act) is False
    assert (await stops.held(step))[0][0] == "open"


@pytest.mark.parametrize("below", [False, True], ids=["the matter", "its step"])
@pytest.mark.parametrize("reserved", [True, False], ids=["reserved", "claimed"])
async def test_a_send_taken_up_before_a_revision_is_settled_with_the_stop(world, below, reserved):
    stops, nora = _Stops(world), _Delivery(world)
    if below:
        matter = await world.intention(ROOM, content="The matter", owed_to=A)
        first = await _scheduled(world, serves=[matter])
    else:
        matter = first = await _scheduled(world)
    _, act = await nora.claim(first)
    if reserved:
        assert await nora.acts.reserve(act)
    latest = await world.intention(
        ROOM, op="revise", base=first, content="Remind A later", owed_to=A,
        delivery="choose_moment", trigger=ONCE, **({"serves": [matter]} if below else {}))
    target = matter if below else latest
    if reserved:
        assert await stops.refused(A, target) == "being_delivered"
    else:
        assert (await stops.stop(A, target)).outcome is COMPLETE
        assert await nora.send(act) is False and nora.sent == []


async def test_a_step_kept_after_its_reconsideration_goes_on_with_what_serves_it(world):
    stops, nora = _Stops(world), _Delivery(world)
    matter, step, deep = await _tree(world)
    left = await _scheduled(world, content="Another step", serves=[matter])
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    async with world.scenario.engine.connect() as conn:
        stop = await conn.scalar(sa.select(INTENTION_STOP.c.graph_id))
    asked = {row["occurrence"]: row for row in await _ask(world)}
    # Each is asked for once, with the ended matter and the person's own act that ended it.
    assert set(asked) == {f"children:{key}" for key in (step, deep, left)}
    assert {(row["graph_id"], row["dependents"][1]) for row in asked.values()} == {(matter, stop)}
    assert len(await _ask(world)) == 3
    assert await _due(nora) == set()
    kept = await _keep(world, step, owed_to=B, serves=[matter])
    assert await _due(nora) == {kept, deep}


async def test_a_step_below_a_held_one_goes_on_once_it_is_kept_itself(world):
    stops, nora = _Stops(world), _Delivery(world)
    matter, step, deep = await _tree(world)
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    await _ask(world)
    kept = await _keep(world, deep, owed_to=A, serves=[step])
    assert await _due(nora) == {kept}


async def test_a_reconsideration_shows_that_the_person_stopped_the_parent(world):
    """From typed fields: the ended parent, the open step and the person's own act."""
    stops, scenario = _Stops(world), world.scenario
    matter, step, _ = await _tree(world)
    ended = await world.closable(ROOM, B, content="Ask B who comes", owed_to=A)
    child = await world.intention(ROOM, content="Tell A who comes", owed_to=A, serves=[ended])
    await world.close(ROOM, ended, await world.message("msg-answer", "Four of us", person=B))
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    await _ask(world)
    asked = {s.dependents[0]: s for s in await SqlGraphStimuli(scenario.engine).read(UNIT)
             if s.asks_children}
    assert (len(asked[step].dependents), asked[child].dependents) == (2, (child,))

    async def shown(key: str) -> str:
        assembled = await _assembler(scenario).assemble(
            "wake", WakeInput((asked[key],)), (),
            PassScope(ReadingRoom("signal", ROOM), UNIT), datetime.now(UTC))
        text = assembled.render()
        return text[text.index("<changes"):text.index("</changes>")]

    stopped, closed = await shown(step), await shown(child)
    assert "parent_ended_revise_or_drop_children" in stopped
    assert "The matter" in stopped and "A step" in stopped
    assert f"Author {A}" in stopped and "Intention stop" in stopped
    assert "Tell A who comes" in closed and "Intention stop" not in closed


async def test_a_jobs_report_goes_ahead_after_a_stop(world):
    """loop.md: a child triggered by its parent's own outcome goes ahead, whatever that was."""
    stops, nora = _Stops(world), _Delivery(world)
    job = {"act_id": "act:generated-job"}
    matter = await world.intention(ROOM, content="The work", owed_to=A)
    report = await _scheduled(world, content="Tell A how it went", serves=[matter])
    async with world.scenario.engine.begin() as conn:
        for key, values in ((matter, {"done_when_form": "act_event", "done_when": job}),
                            (report, {"trigger": {"kind": "condition", "form": "act_event",
                                                  "value": job}})):
            await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == key).values(**values))
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    assert await _due(nora) == {report} and await _ask(world) == []


async def test_no_page_is_read_for_a_step_until_it_is_kept(world):
    engine = world.scenario.engine
    stops = _Stops(world)
    matter = await world.intention(ROOM, content="The matter", owed_to=A)
    middle = await world.intention(ROOM, content="A step", owed_to=A, serves=[matter])
    step = await _scheduled(world, content="Watch the price", serves=[middle])
    maintain = {"form": "maintain", "done_when_form": None, "done_when": None,
                "holds_while_form": "predicate",
                "holds_while": {"graph_id": "x", "path": ["y"], "equals": 1}}
    achieve = {"form": "achieve", "done_when_form": "act_event",
               "done_when": {"own_delivery": True}, "holds_while_form": None, "holds_while": None}
    await world.scenario.graph.create(ENTITY, {
        "id": "entity:page", "unit": UNIT, "kind": "entity", "basis": "inferred",
        "reasoning": "deduced", "confidence": "high", "state": "admitted", "writer": "fixture",
        "exposure": "external", "name": "A page", "source_ref_kind": "page",
        "source_ref_value": "https://public.example/price", "asserted_at": datetime.now(UTC),
    })
    results = SqlWatchResults(engine, world.acts._registration, ("page",))

    async def polled(key: str) -> bool:
        async with engine.begin() as conn:
            await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == key).values(**maintain))
        await world.edge(key, "entity:page", "watches")
        async with results.next(None, UNIT) as attempt:
            return attempt is not None

    assert await polled(step)
    assert (await stops.stop(A, matter)).outcome is COMPLETE
    async with results.next(None, UNIT) as attempt:
        assert attempt is None
    assert await stops.rows(EDGE, EDGE.c.type == "watches", EDGE.c.state == "live") == 1
    await _ask(world)
    async with engine.begin() as conn:  # the form admission revises, which `polled` sets again
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == step).values(**achieve))
    kept = await _keep(world, step, owed_to=A)
    assert await polled(kept)
