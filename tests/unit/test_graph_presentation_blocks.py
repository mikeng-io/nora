"""Graph presentation blocks keep the registry, retrieval status and subject."""

from dataclasses import replace
from xml.etree import ElementTree

import pytest

from nora.domain.block_types import BLOCK_TYPES
from nora.domain.blocks import BlockDeclaration, assemble, assemble_declared
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.identity import room_handle
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.adapters.wake_blocks import wake_blocks
from nora.memory.domain.pass_inputs import WakeInput
from nora.memory.domain.presentations import EntityAnchor
from nora.memory.domain.retrieval import RetrievalBounds, RetrievalResult, RetrievedEdge
from tests.unit.test_graph_row_render import CLAIM, DM_ROOMS, EARLIER, GROUP, NOW

BOUNDS = RetrievalBounds(2, 8, 40, EARLIER, NOW)
SUBJECT = EntityAnchor("fixture-entity", "fixture-person")
NAMES = {"fixture-person": "Fixture <name>"}
KINDS = ("profiles", "intentions_and_situations", "lessons", "connected_records")


def test_graph_types_describe_their_owning_store() -> None:
    stores = {
        "profiles": "cognitive_graph.profile",
        "intentions_and_situations": "cognitive_graph.standing",
        "lessons": "cognitive_graph.lessons",
        "connected_records": "cognitive_graph.related",
    }
    for name, store in stores.items():
        assert bool(BLOCK_TYPES[name].description) == (name != "intentions_and_situations")
        assert BLOCK_TYPES[name].store == store


@pytest.mark.parametrize("status", ["empty", "unavailable", "partial"])
def test_graph_blocks_render_retrieval_status(status) -> None:
    blocks = GraphPresentationBlocks(NOW, GROUP, DM_ROOMS)
    row = replace(CLAIM, edges=(RetrievedEdge("about", CLAIM.graph_id, SUBJECT.graph_id),))
    result = RetrievalResult(
        status if status != "empty" else "nothing_found", BOUNDS,
        () if status == "empty" else (row,),
        ("rows",) if status == "partial" else (),
        'a read failed: <fixture> "cause"' if status == "unavailable" else None,
    )
    instances = (
        blocks.profiles_block(result, (SUBJECT,), NAMES)[0],
        blocks.standing_block(result, "signal:room", {SUBJECT.graph_id: "signal:room"})[0],
        blocks.lessons_block(result, result.rows),
        blocks.related_block(result, result.rows),
    )
    declaration = tuple(
        BlockDeclaration(name, i, "Read a graph presentation") for i, name in enumerate(KINDS)
    )
    rendered = assemble_declared(declaration, instances)
    assert assemble(instances, sep="\n\n") == rendered
    elements = ElementTree.fromstring(  # noqa: S314 - rendered test fixtures
        "<context>" + rendered + "</context>",
    )
    assert tuple(element.tag for element in elements) == KINDS
    assert {element.get("status") for element in elements} == {status}
    if status == "unavailable":
        assert {element.get("cause") for element in elements} == {result.cause}
    if status == "partial":
        assert {element.get("limit") for element in elements} == {"rows"}
        assert all(row.graph_id in "".join(elements[i].itertext()) for i in (0, 2, 3))
    else:
        assert all(not "".join(element.itertext()).strip() for element in elements)


def test_live_standing_keeps_status_without_a_redundant_description() -> None:
    blocks = GraphPresentationBlocks(NOW, GROUP, DM_ROOMS)
    block, _shown = blocks.standing_block(
        RetrievalResult("unavailable", BOUNDS, cause="fixture-read-failed"),
        "signal:room", {SUBJECT.graph_id: "signal:room"},
    )
    assert block.render() == (
        '<intentions_and_situations status="unavailable" cause="fixture-read-failed"/>'
    )


def test_profiles_are_one_block_naming_each_subject_by_id() -> None:
    blocks = GraphPresentationBlocks(NOW, GROUP, DM_ROOMS)
    other = EntityAnchor("fixture-other-entity", "fixture-other")
    block, _ = blocks.profiles_block(
        RetrievalResult("nothing_found", BOUNDS), (SUBJECT, other),
        {**NAMES, "fixture-other": "Another fixture name"},
    )
    rendered = assemble_declared((BlockDeclaration("profiles", 0, "Read claims"),), [block])
    [profiles] = ElementTree.fromstring("<context>" + rendered + "</context>")  # noqa: S314
    assert rendered.count("description=") == 1
    assert [row.get("subject_id") for row in profiles] == ["fixture-entity", "fixture-other-entity"]
    assert all("name" not in row.attrib for row in profiles)


def test_nora_and_a_default_unit_without_graph_nodes_stay_two_subjects() -> None:
    from nora.memory.adapters.pass_anchors import _collective

    block, _ = GraphPresentationBlocks(NOW, GROUP, DM_ROOMS).profiles_block(
        RetrievalResult("nothing_found", BOUNDS), _collective((), "nora", {}), {},
    )
    rendered = assemble_declared((BlockDeclaration("profiles", 0, "Read claims"),), [block])
    [profiles] = ElementTree.fromstring("<context>" + rendered + "</context>")  # noqa: S314
    assert [(row.get("subject_id"), row.get("kind")) for row in profiles] == [
        ("nora:nora", "you"), ("unit:nora", "unit"),
    ]


def test_wake_does_not_assign_a_second_room_reference_to_an_unresolved_alias():
    alias = "signal:alias"
    row = replace(CLAIM, origin_room=alias, room_id=None)
    stimulus = GraphStimulus("unit", "new_item", row.graph_id, NOW, "claim", room=alias)
    builder = GraphPresentationBlocks(NOW, GROUP, DM_ROOMS)
    result = RetrievalResult("ok", BOUNDS, rows=(row,))
    (changes, _), _, _ = wake_blocks(WakeInput((stimulus,)), result, builder, ())
    text = changes.render()
    assert row.content in text and room_handle(alias) not in text
    assert 'scope="unit"' not in text


def test_an_ended_parent_shows_the_children_it_asks_the_wake_to_revise_or_drop():
    parent = replace(CLAIM, graph_id="plan", kind="intention", state="ended", content="Plan it.")
    child = replace(parent, graph_id="remind", state="open", content="Remind them.")
    stimulus = GraphStimulus("unit", "dependency", "plan", NOW, "verify", room="signal:room",
                             dependents=("remind",), occurrence="children:remind")
    builder = GraphPresentationBlocks(NOW, GROUP, DM_ROOMS)
    result = RetrievalResult("ok", BOUNDS, rows=(parent, child))
    (changes, _), _, _ = wake_blocks(WakeInput((stimulus,)), result, builder, ())
    text = changes.render()
    assert 'kind="parent_ended_revise_or_drop_children"' in text
    assert "Plan it." in text and "Remind them." in text
    other = replace(stimulus, occurrence="revision")
    (changes, _), _, _ = wake_blocks(WakeInput((other,)), result, builder, ())
    assert "Remind them." not in changes.render()
