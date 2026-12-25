"""A plan's place, from the proposal that names it to the point that a map search gives."""

import pytest
import sqlalchemy as sa

from nora.app.plan_places import PlanPlaces
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory import wire
from tests.infra.test_graph_propose import claim_payload, propose, topic, wake_scope
from tests.infra.test_retrieval_scope import scenario as scenario

HALL = {"name": "Cedar Hall", "search": "Cedar Hall Kyoto"}
POINT = (35.01, 135.76)
#: Said in one line: the day and the hour, the town and the place, how many for now, and booked.
SAID = "27/11 1900 Kyoto Cedar Hall, 9 people (for now), booked"


class _Map:
    def __init__(self, answer) -> None:
        self.answer, self.asked = answer, []

    async def __call__(self, name, search):
        self.asked.append((name, search))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def _plan(scenario, **parts):
    await scenario.item("observed-source", SAID)
    with wake_scope("observed-source"):
        [_, plan] = (await propose(scenario, [topic(), claim_payload(**{
            "part": "situation", "sort": "plan", "title": "Dinner", "summary": "Booked for nine.",
            "content": "A dinner for nine, for now. It is booked.", "about": [{
                "target": "generated-topic", "reasoning": "deduced", "confidence": "high"}],
            "valid_from": "2030-11-27T19:00+08:00", "valid_to": "2030-11-27T23:59+08:00",
            "places": [HALL], **parts})]))["operations"]
    assert plan["status"] == "admitted", plan
    return plan["id"]


async def _places(scenario, id_):
    async with scenario.engine.connect() as conn:
        return await conn.scalar(sa.select(CLAIM.c.places).where(CLAIM.c.id == id_))


async def _look(scenario, search, *, known=(), times=1):
    now = [0.0]
    job = PlanPlaces(wire.SqlPlansToPlace(scenario.engine), search, lambda: known,
                     mono=lambda: now[0])
    for _ in range(times):
        job.poll()
        await job.drain()
        now[0] += 3600


async def test_a_place_is_looked_up_once_and_stays_when_the_plan_moves(scenario):
    plan, found = await _plan(scenario), _Map(POINT)
    await _look(scenario, found, times=3)
    assert found.asked == [("Cedar Hall", "Cedar Hall Kyoto")]
    held = [{**HALL, "looked_up": True, "point": list(POINT)}]
    assert await _places(scenario, plan) == held
    with wake_scope("observed-source", plan):
        [moved] = (await propose(scenario, [claim_payload(
            op="revise", base=plan, part="situation", content="The dinner is a day later.",
            title="Dinner", summary="A day later.", valid_from="2030-11-28T19:00+08:00",
        )]))["operations"]
    assert await _places(scenario, moved["id"]) == held
    await _look(scenario, found)
    assert len(found.asked) == 1


@pytest.mark.parametrize(("parts", "known", "answer", "asked", "held"), [
    ({}, (), None, 1, {**HALL, "looked_up": True}),
    ({}, (), OSError("away"), 3, HALL),
    ({}, (PersonRef("x", "Hall"),), POINT, 0, {**HALL, "looked_up": True}),
    ({"places": [{"name": "at Ada's"}]}, (), POINT, 0, {"name": "at Ada's"}),
    ({"valid_from": "2020-11-27T00:00+08:00", "valid_to": "2020-11-27T23:59+08:00"}, (), POINT, 0,
     HALL),
    ({"sort": "ongoing"}, (), POINT, 0, HALL),
], ids=["none or several", "the map is away", "somebody's name", "a home", "over", "no plan"])
async def test_no_point_is_kept_and_nothing_sent_that_should_not_be(
    scenario, parts, known, answer, asked, held,
):
    plan, search = await _plan(scenario, **parts), _Map(answer)
    await _look(scenario, search, known=known, times=3)
    assert len(search.asked) == asked
    assert await _places(scenario, plan) == [held]
