"""A text of Nora's that did not go out, from the pass that wrote it through the store to a later
pass in the room. The examples are invented."""

from dataclasses import replace

import pytest

from nora.agent.egress import holds_nothing_barred, internal_span
from nora.domain.lineage import LiveRoom, RoomFacts
from nora.infra.sql.cognitive_graph_schema import NORA_PASS_OUTPUT
from nora.memory import ActAuthority, ActEnvelope, act_pass, record_pass_expression
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.domain.retrieval import ReadingRoom
from tests.infra.test_pass_leftovers import CONTEXT, wiring
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    PERSON,
    ROOM,
    UNIT,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario

DRAFT = "Shall we ask the harbour office whether the ferry still sails on the first of March?"
SECRET = "The lighthouse committee meets beside the blue cabinet after sunrise."  # noqa: S105
ALONE = LiveRoom(frozenset({PERSON}))
HERE = RoomFacts("signal", frozenset({ROOM}), UNIT, frozenset({PERSON}))


@pytest.fixture
async def room(scenario):
    await scenario.item("said", "Does the ferry sail in March?")
    await scenario.item("secret", SECRET, exposure="internal")
    return scenario


async def in_a_pass(scenario, pass_id, live, *reads, wrote=None):
    """What a pass in the room is shown, and what its guard finds in `DRAFT`."""
    context = replace(CONTEXT, pass_id=pass_id, occasion="proactive")
    authority = ActAuthority(context.unit, room=context.room, pass_context=context)
    lines = []
    with act_pass(authority, ActEnvelope(wiring(scenario)[1])):
        for id_ in reads:
            found = await scenario.service().retrieve(
                ReadingRoom("signal", ROOM, live), references(id_), replace(BOUNDS, depth=0))
            assert [row.graph_id for row in found.rows] == [id_], found
            lines.append(render_graph_rows(
                found.rows, now=AT, reading_room=HERE, dm_rooms=frozenset()))
        if wrote is not None:
            await record_pass_expression([{"role": "assistant", "content": [{"text": wrote}]}],
                                         clean=holds_nothing_barred)
        return lines, internal_span(DRAFT)


@pytest.mark.parametrize(("wrote", "reads", "later", "stopped"), [
    pytest.param(DRAFT, ["said"], ALONE, False, id="nothing barred in it"),
    pytest.param(f"{DRAFT} {SECRET}", ["said", "secret"], ALONE, True, id="barred words in it"),
    pytest.param(DRAFT, [], ALONE, True, id="nobody asked who was there"),
    pytest.param(DRAFT, ["said"], LiveRoom(frozenset({PERSON, OTHER})), True, id="one more there"),
    pytest.param(DRAFT, ["said"], LiveRoom(frozenset({PERSON}), unnamed=1), True,
                 id="somebody unknown there"),
])
async def test_a_kept_draft_is_said_again_only_if_it_was_clean_and_to_the_same_people(
    room, wrote, reads, later, stopped,
):
    await in_a_pass(room, "first", ALONE, *reads, wrote=wrote)
    async with room.engine.connect() as conn:
        [row] = (await conn.execute(NORA_PASS_OUTPUT.select())).mappings()
    assert row["exposure"] == "internal"
    [line], found = await in_a_pass(room, "second", later, row["graph_id"])
    assert DRAFT in line and ("Do not share." in line) is stopped, line
    assert (found is not None) is stopped
