"""A whole reflection pass over the open matters of a unit, with a scripted model: what it is
shown, and what becomes of a note about a matter that is held already."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory import WakeClosed
from nora.testing.scripted_agent import ScriptedTurn
from tests.builders import HONG_KONG
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import (
    WakeModel,
    _prompt_blocks,
    _stored_message,
    claim,
    observation,
    runner,
)

BASIS = {"reasoning": "deduced", "confidence": "high"}
#: Ahead of the clock on the wall too, by which a pass checks what it writes.
DINNER = datetime.now(UTC) + timedelta(days=5)


async def _held(scenario, **fields) -> None:
    await pointers(scenario)
    await _stored_message(scenario, "said", "Theo can come to the Christmas dinner too.")
    await scenario.claim("dinner", **{
        "part": "situation", "sort": "question", "title": "聖誕聚會安排未定",
        "summary": "大家想聖誕節一齊食飯，日子同地點未定。", "content": {"text": "四個人想去。"},
        "exposure": "external", "origin_room": f"signal:{ROOM}", "identities": [PERSON],
        "asserted_at": AT, **fields})


def _note(title: str, content: str, **fields) -> dict:
    return {"op": "create_claim", "part": "situation", "sort": "plan", "title": title,
            "summary": content, "content": content, "citations": ["said"],
            "about": [{"target": "person-here", **BASIS}], **BASIS, **fields}


async def _pass(scenario, *operations: dict) -> WakeModel:
    model = WakeModel([
        ScriptedTurn(tool_calls=[("graph_read", {"id": "dinner"})]),
        *(ScriptedTurn(tool_calls=[("graph_propose", {"operations": [one]})])
          for one in operations)])
    assert await runner(scenario, model, turns=8).run(claim(observation("said"))) == WakeClosed()
    return model


async def _live(scenario) -> list[str]:
    async with scenario.engine.connect() as conn:
        return list(await conn.scalars(sa.select(CLAIM.c.title).where(
            CLAIM.c.part == "situation", CLAIM.c.state == "live").order_by(CLAIM.c.title)))


async def test_a_pass_is_shown_the_open_matters_and_a_new_word_about_one_revises_it(scenario):
    await _held(scenario, sort="plan", valid_from=DINNER, valid_to=DINNER)
    model = await _pass(scenario, _note(
        "聖誕聚會", "五個人去，Theo 都得。", op="revise", base="dinner",
        valid_to=DINNER.isoformat()))
    [shown] = _prompt_blocks(model).findall("open_matters/matter")
    assert (shown.get("id"), shown.get("sort")) == ("dinner", "plan")
    for day in ("begins", "until"):
        assert shown.get(day, "").startswith(f"{DINNER.astimezone(HONG_KONG):%Y-%m-%d}")
    assert "聖誕聚會安排未定" in shown.text and "日子同地點未定" in shown.text
    assert "revise it" in model.system and "<open_matters>" in model.system
    assert await _live(scenario) == ["聖誕聚會"]


async def test_the_same_matter_in_other_words_without_a_day_is_refused_with_the_one_to_revise(
    scenario,
):
    await _held(scenario)
    again = _note("聖誕食飯", "Theo 都會嚟。")
    model = await _pass(scenario, again, {**again, "op": "revise", "base": "dinner"})
    said = json.dumps(model.seen[-1], ensure_ascii=False)
    assert "same_matter" in said and "held already that looks like this one: [dinner]" in (
        said.replace("one: dinner", "one: [dinner]"))
    assert await _live(scenario) == ["聖誕食飯"], "one matter, revised"


async def test_two_dinners_of_one_week_stay_two(scenario):
    await _held(scenario, title="Dinner with the hikers", sort="plan", valid_to=DINNER)
    other = _note("Dinner with the hikers' cousins", "It is two days after the other one.",
                  valid_to=(DINNER + timedelta(days=2)).isoformat())
    model = await _pass(scenario, other)
    assert "same_matter" not in json.dumps(model.seen[-1])
    assert await _live(scenario) == ["Dinner with the hikers", "Dinner with the hikers' cousins"]


async def test_another_matter_that_sounds_the_same_is_kept_once_its_writer_says_what_it_is(
    scenario,
):
    await _held(scenario)
    office = _note("聖誕食飯", "公司聖誕飯，同屋企嗰餐唔同。")
    model = await _pass(scenario, office, {**office, "apart": "It is the office party."})
    assert "same_matter" in json.dumps(model.seen[-1])
    assert await _live(scenario) == ["聖誕聚會安排未定", "聖誕食飯"]
