"""A plan's place, from the proposal that names it to the point that a map search gives."""

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.app.plan_places import PlanPlaces
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import CLAIM, REGISTRY
from nora.memory import wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from tests.infra.test_claim_parts import SHOWN
from tests.infra.test_graph_propose import claim_payload, propose, topic, wake_scope
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import AT, PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

HALL = {"name": "Cedar Hall", "town": "Kyoto"}
POINT = (35.01, 135.76)
ADA = (PersonRef("ada", "Ada"),)
ADAS = {"name": "ada屋企", "town": "京都"}
WHEN = {"name": "Cedar Hall", "town": "Kyoto 27/11"}
SENTENCE = {"name": "Cedar Hall", "town": "Kyoto, for dinner with everybody from the office"}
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


async def _plan(scenario, *, event_places=None, **parts):
    await scenario.item("observed-source", SAID)
    with wake_scope("observed-source"):
        [_, plan] = (await propose(scenario, [topic(), claim_payload(**{
            "part": "situation", "sort": "plan", "title": "Dinner", "summary": "Booked for nine.",
            "content": "A dinner for nine, for now. It is booked.", "about": [{
                "target": "generated-topic", "reasoning": "deduced", "confidence": "high"}],
            "valid_from": "2030-11-27T19:00+08:00", "valid_to": "2030-11-27T23:59+08:00",
            "places": [HALL], **parts})], event_places=event_places))["operations"]
    assert plan["status"] == "admitted", plan
    return plan["id"]


async def _places(scenario, id_, *, linked=False):
    """The places of a claim: what was found of each, or what each is linked as."""
    async with scenario.engine.connect() as conn:
        places = await conn.scalar(sa.select(CLAIM.c.places).where(CLAIM.c.id == id_))
    links = [place.pop("entities", None) for place in places or ()]
    return links if linked else places


async def _look(scenario, search, *, known=ADA, times=1):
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
    assert found.asked == [("Cedar Hall", "Kyoto")]
    held = [{**HALL, "looked_up": True, "point": list(POINT)}]
    assert await _places(scenario, plan) == held
    links = await _places(scenario, plan, linked=True)
    assert all(links), "looking a place up leaves its links"
    with wake_scope("observed-source", plan):
        [moved] = (await propose(scenario, [claim_payload(
            op="revise", base=plan, part="situation", content="The dinner is a day later.",
            title="Dinner", summary="A day later.", valid_from="2030-11-28T19:00+08:00",
        )]))["operations"]
    assert await _places(scenario, moved["id"]) == held
    assert await _places(scenario, moved["id"], linked=True) == links
    await _look(scenario, found)
    assert len(found.asked) == 1


@pytest.mark.parametrize(("parts", "known", "answer", "asked", "held"), [
    ({}, ADA, None, 1, {**HALL, "looked_up": True}),
    ({}, ADA, OSError("away"), 2, HALL),
    ({}, (), POINT, 0, HALL),
    ({}, (PersonRef("x", "Hall"),), POINT, 0, {**HALL, "looked_up": True}),
    ({"places": [ADAS]}, ADA, POINT, 0, {**ADAS, "looked_up": True}),
    ({"places": [WHEN]}, ADA, POINT, 0, {**WHEN, "looked_up": True}),
    ({"places": [SENTENCE]}, ADA, POINT, 0, {**SENTENCE, "looked_up": True}),
    ({"places": [{"name": "at Ada's"}]}, ADA, POINT, 0, {"name": "at Ada's"}),
    ({"valid_from": "2020-11-27T00:00+08:00", "valid_to": "2020-11-27T23:59+08:00"}, ADA, POINT, 0,
     HALL),
    ({"sort": "ongoing"}, ADA, POINT, 0, HALL),
], ids=["none or several", "the map is away", "nobody is known yet", "somebody's name",
        "a name against chinese", "a day beside the town", "more than a town", "a home",
        "over", "no plan"])
async def test_no_point_is_kept_and_nothing_sent_that_should_not_be(
    scenario, parts, known, answer, asked, held,
):
    plan, search = await _plan(scenario, **parts), _Map(answer)
    await _look(scenario, search, known=known, times=3)
    assert len(search.asked) == asked
    assert await _places(scenario, plan) == [held]


async def test_one_that_gets_no_answer_does_not_keep_the_next_waiting(scenario):
    plan = {**SHOWN, "part": "situation", "sort": "plan"}
    later = datetime(2030, 11, 27, tzinfo=UTC)
    for key, name in (("first", "Elm House"), ("second", "Cedar Hall")):
        await scenario.claim(key, **plan, valid_from=later, places=[
            {"name": name, "town": "Kyoto"}])
        later += timedelta(days=1)

    async def search(name, _town):
        if name == "Elm House":
            raise ValueError("an answer it cannot read")
        return POINT

    await _look(scenario, search, times=2)
    assert "looked_up" not in (await _places(scenario, "first"))[0]
    assert (await _places(scenario, "second"))[0]["point"] == list(POINT)


async def test_a_plan_that_is_not_read_is_not_looked_up(scenario):
    plan = {**SHOWN, "part": "situation", "sort": "plan", "places": [HALL]}
    await scenario.claim("operator", **{**plan, "exposure": "operator"})
    await scenario.claim("forgotten", **plan)
    await scenario.claim("taken back", **plan)
    async with scenario.engine.begin() as conn:  # before the row itself is cleared
        await conn.execute(sa.update(REGISTRY).where(REGISTRY.c.id == "taken back").values(
            state="tombstoned", tombstoned_at=AT, content_hash="0" * 64))
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=("forgotten",), at=AT)
    found = _Map(POINT)
    await _look(scenario, found, times=3)
    assert found.asked == []


@pytest.mark.parametrize(("saved", "held"), [
    ({"Cedar Hall": ("circle", "p1")}, {**HALL, "circle": "circle", "place": "p1"}),
    ({"Cedar Hall": ("", "")}, {"name": "Cedar Hall"}),
    (None, {"name": "Cedar Hall"}),
], ids=["a saved place", "somebody's home", "the saved places cannot be read"])
async def test_no_map_is_asked_for_a_place_somebody_saved(scenario, saved, held):
    async def names(_unit, _circles, _names):
        if saved is None:
            raise OSError("no answer")
        return saved

    plan, found = await _plan(scenario, event_places=names), _Map(POINT)
    await _look(scenario, found, times=2)
    assert found.asked == []
    assert await _places(scenario, plan) == [held]


async def test_beside_a_saved_place_only_the_other_is_looked_up(scenario):
    saved = {"name": "Elm House", "town": "Kyoto", "place": "p1"}
    day = datetime(2030, 11, 27, tzinfo=UTC)
    for n, places in enumerate(([saved], [saved, HALL])):
        await scenario.claim(f"plan-{n}", **SHOWN, part="situation", sort="plan", places=places,
                             valid_from=day + timedelta(days=n))
    found = _Map(POINT)
    await _look(scenario, found)  # one look: a plan with a saved place alone takes no turn
    assert found.asked == [("Cedar Hall", "Kyoto")]
