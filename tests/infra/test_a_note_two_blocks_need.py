"""A note that the profiles or the lessons show is also there for the block that asks about it."""

from datetime import timedelta

import pytest

from nora.domain.graph_stimuli import GraphStimulus
from nora.memory.domain.pass_inputs import ProactiveInput, WakeInput
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_retrieval_scope import AT, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_review_admission import changed_tally
from tests.infra.test_situation_staleness import intention


async def _shown(scenario, kind, data):
    result = await _assembler(scenario).assemble(kind, data, (), SCOPE, NOW)
    return result, {block.name: str(block.body) for block in result.blocks}


@pytest.mark.parametrize(("part", "about", "block", "kind", "source"), [
    ("lesson", "nora-pointer", "lessons", "aggregate_crossing", "lesson_tally"),
    ("fact", "unit-pointer", "profiles", "dependency", "claim"),
], ids=["the lesson people contradicted", "the note whose basis changed"])
async def test_a_reflection_reads_what_woke_it_though_another_block_shows_it(
    scenario, part, about, block, kind, source,
):
    await pointers(scenario)
    await scenario.claim("lesson", part=part, content={"text": "Kayaks on Sunday"})
    await write_edge(scenario, "lesson", about, "about")
    if source == "lesson_tally":
        await changed_tally(scenario, "a plan that did not work out")
    woken = GraphStimulus(UNIT, kind, "lesson", AT, source)

    result, blocks = await _shown(scenario, "wake", WakeInput((woken,)))

    assert "Kayaks on Sunday" in blocks[block]
    assert "Kayaks on Sunday" in blocks["changes"] and result.agenda_stimuli == (woken,)


async def test_a_due_plan_is_shown_with_the_note_it_rests_on_though_the_profile_shows_it(scenario):
    await pointers(scenario)
    await scenario.claim("note", content={"text": "Kayaks on Sunday"})
    await write_edge(scenario, "note", "person-here", "about")
    await intention(scenario, "plan", deadline=AT + timedelta(minutes=30))
    await write_edge(scenario, "plan", "note", "rests_on")

    _, blocks = await _shown(scenario, "proactive", ProactiveInput("plan", eligible_at=AT))

    assert "Kayaks on Sunday" in blocks["profiles"]
    assert "Kayaks on Sunday" in blocks["intention_due_now"]
