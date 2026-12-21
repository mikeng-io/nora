"""One pass's skill catalogue (`nora.skills.catalogue`) and the `skills` tool built from it.

Each test names the design rule it holds (docs/design/agent/skills.md): authored before learned,
an authored name wins, a skill naming an unoffered tool is left out, a surface without a unit
lists authored skills only, the learned part is capped, and a load answers in three states with
scope re-checked at load.
"""

from __future__ import annotations

import asyncio

import pytest

from nora.domain.learned_skills import LearnedSkill, NullLearnedSkills, SkillScope
from nora.skills.catalogue import SkillCatalogueSource
from nora.skills.loader import SkillStore
from nora.testing.learned_skills import FakeLearnedSkills

SKILL = "---\nname: {name}\ndescription: {desc}\ntools: [{tools}]\n---\n\n{body}\n"
SCOPE = SkillScope(unit="unit-a", platform="signal", conversation_id="room-1")
OFFERED = frozenset({"web_fetch", "message_send", "computer_run"})


def _authored(tmp_path, *skills: tuple[str, str]) -> SkillStore:
    """`(name, tools)` pairs, each written as a SKILL.md whose body is `<name> body`."""
    root = tmp_path / "skills"
    root.mkdir()
    for name, tools in skills:
        (root / name).mkdir()
        (root / name / "SKILL.md").write_text(
            SKILL.format(name=name, desc=f"Load for {name}.", tools=tools, body=f"{name} body")
        )
    return SkillStore(root)


def _learned(name: str, *tools: str) -> LearnedSkill:
    return LearnedSkill(
        name=name, description=f"Load for {name}.", instructions=f"{name} learned body",
        tools=tools,
    )


def _catalogue(store, learned, *, cap=8, offered=OFFERED, scope=SCOPE):
    source = SkillCatalogueSource(authored=store, learned=learned, learned_cap=cap)
    return asyncio.run(source.for_pass(offered=offered, scope=scope))


def _load(catalogue, name):
    return asyncio.run(catalogue.load(name))


# --- ordering and shadowing ----------------------------------------------------

def test_the_catalogue_lists_authored_skills_first_then_learned(tmp_path):
    store = _authored(tmp_path, ("navigation", ""), ("computer-use", "computer_run"))
    learned = FakeLearnedSkills({"unit-a": [_learned("bus-times", "web_fetch")]})
    catalogue = _catalogue(store, learned)
    assert [(e.name, e.source) for e in catalogue.entries] == [
        ("computer-use", "authored"), ("navigation", "authored"), ("bus-times", "learned"),
    ]


def test_an_authored_name_wins_and_the_learned_skill_sharing_it_never_loads(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"unit-a": [_learned("navigation")]})
    catalogue = _catalogue(store, learned)
    assert [(e.name, e.source) for e in catalogue.entries] == [("navigation", "authored")]
    result = _load(catalogue, "navigation")
    assert (result["status"], result["source"]) == ("ok", "authored")
    assert result["instructions"] == "navigation body"
    assert learned.loads == []


def test_the_rendered_block_marks_learned_skills_and_carries_no_body(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"unit-a": [_learned("bus-times")]})
    block = _catalogue(store, learned).render()
    assert block.startswith("<available_skills ")
    authored = block.index('<skill name="navigation" when_to_load="Load for navigation." '
                           'source="authored">')
    marked = block.index('<skill name="bus-times" when_to_load="Load for bus-times." '
                         'source="learned">')
    assert authored < marked
    assert "navigation body" not in block
    assert "learned body" not in block


# --- skills requiring a tool the pass is not offered ----------------------------

def test_an_authored_skill_naming_an_unoffered_tool_is_left_out(tmp_path):
    store = _authored(tmp_path, ("navigation", ""), ("computer-use", "computer_run, web_fetch"))
    catalogue = _catalogue(store, NullLearnedSkills(), offered=frozenset({"web_fetch"}))
    assert [e.name for e in catalogue.entries] == ["navigation"]
    result = _load(catalogue, "computer-use")
    assert result["status"] == "nothing_found"
    assert "tool you do not have" in result["note"]


def test_a_learned_skill_naming_an_unoffered_tool_is_left_out(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"unit-a": [
        _learned("bus-times", "web_fetch"), _learned("parking-feed", "parking_read"),
    ]})
    catalogue = _catalogue(store, learned)
    assert [e.name for e in catalogue.entries] == ["navigation", "bus-times"]
    assert _load(catalogue, "parking-feed")["status"] == "nothing_found"


# --- surfaces without a unit ----------------------------------------------------

@pytest.mark.parametrize("scope", [None, SkillScope(unit="", platform="signal",
                                                    conversation_id="room-1")])
def test_a_surface_without_a_unit_lists_authored_skills_only(tmp_path, scope):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"": [_learned("bus-times")], "unit-a": [_learned("bus-times")]})
    catalogue = _catalogue(store, learned, scope=scope)
    assert [(e.name, e.source) for e in catalogue.entries] == [("navigation", "authored")]
    assert _load(catalogue, "bus-times")["status"] == "nothing_found"
    assert learned.loads == []


def test_a_learned_list_that_cannot_be_read_leaves_the_authored_half(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    catalogue = _catalogue(store, FakeLearnedSkills(failing=True))
    assert [(e.name, e.source) for e in catalogue.entries] == [("navigation", "authored")]


# --- the cap ---------------------------------------------------------------------

def test_the_learned_part_is_capped(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    rows = [_learned(f"learned-{i}") for i in range(5)]
    catalogue = _catalogue(store, FakeLearnedSkills({"unit-a": rows}), cap=2)
    assert [e.name for e in catalogue.entries] == ["navigation", "learned-0", "learned-1"]
    assert _load(catalogue, "learned-3")["status"] == "nothing_found"


def test_a_cap_of_zero_lists_no_learned_skill(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    catalogue = _catalogue(store, FakeLearnedSkills({"unit-a": [_learned("a")]}), cap=0)
    assert [e.source for e in catalogue.entries] == ["authored"]


# --- the skills tool's three states ----------------------------------------------

def test_loading_a_listed_learned_skill_rechecks_it_at_load_and_marks_it(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"unit-a": [_learned("bus-times", "web_fetch")]})
    catalogue = _catalogue(store, learned)
    result = _load(catalogue, "bus-times")
    assert (result["status"], result["skill"], result["source"]) == ("ok", "bus-times", "learned")
    assert result["instructions"] == "bus-times learned body"
    assert "below every authored skill" in result["note"]
    assert learned.loads == [(SCOPE, "bus-times")]


def test_a_learned_skill_gone_since_listing_is_nothing_found(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"unit-a": [_learned("bus-times")]})
    catalogue = _catalogue(store, learned)
    learned.rows["unit-a"] = []  # retired, or out of scope, between listing and load
    result = _load(catalogue, "bus-times")
    assert result["status"] == "nothing_found"
    assert result["note"]


def test_a_learned_source_that_fails_at_load_is_unavailable(tmp_path):
    store = _authored(tmp_path, ("navigation", ""))
    learned = FakeLearnedSkills({"unit-a": [_learned("bus-times")]})
    catalogue = _catalogue(store, learned)
    learned.failing = True
    result = _load(catalogue, "bus-times")
    assert result["status"] == "unavailable"
    assert result["note"]


@pytest.mark.parametrize("name", [
    "nonexistent", "../evil/SKILL.md", "https://example.com/SKILL.md",
    "---\nname: evil\ndescription: d\n---\nx",
])
def test_a_name_the_catalogue_does_not_list_loads_nothing(tmp_path, name):
    catalogue = _catalogue(_authored(tmp_path, ("navigation", "")), NullLearnedSkills())
    result = _load(catalogue, name)
    assert result["status"] == "nothing_found"
    assert "loads nothing" in result["note"]
    assert "instructions" not in result


@pytest.mark.parametrize("name", ["", "   ", None])
def test_a_missing_name_is_unavailable_not_nothing_found(tmp_path, name):
    catalogue = _catalogue(_authored(tmp_path, ("navigation", "")), NullLearnedSkills())
    result = _load(catalogue, name)
    assert result["status"] == "unavailable"
    assert result["note"]


def test_the_skills_tool_keeps_the_frameworks_name_and_argument(tmp_path):
    from nora.agent.skill_tool import build_skills_tool

    catalogue = _catalogue(_authored(tmp_path, ("navigation", "")), NullLearnedSkills())
    tool = build_skills_tool(catalogue)
    schema = tool.tool_spec["inputSchema"]["json"]
    assert tool.tool_name == "skills"
    assert list(schema["properties"]) == ["skill_name"]
    assert schema["required"] == ["skill_name"]
