"""`[cards]` off: a relay that holds no drafts leaves every pass with the tools, the order and the
words of a registry that has none, and turning it on adds one tool to a called turn and changes no
other. That those are the words of the release before is a measurement, not a test."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.config_cards import CardsConfig, check_cards
from nora.obs.metrics import Metrics
from tests.unit.test_tool_registry import _deliverer, _FakePersons, _FakeStore

TOOLS = {"draft_create", "offer_create"}
#: How each pass asks for its tools.
PASSES: dict[str, dict[str, Any]] = {
    "called": {"engagement": True}, "called, tools deferred": {"engagement": True, "defer": True},
    "proactive": {"fire_turn": True, "engagement": True},
    "relay": {"fire_turn": True, "relay_turn": True}, "reflection": {"dream_adaptor": "generated"},
    "worker": {"subagent_job": "generated-job"},
}


def _registry(drafts: object | None) -> ToolRegistry:
    return ToolRegistry(relay=SimpleNamespace(drafts=drafts))  # type: ignore[arg-type]


def _told(
    registry: ToolRegistry, **asked: Any,
) -> tuple[list[tuple[str, Any]], str, list[tuple[str, int]]]:
    """All a model learns of its tools, in order: the specs, the catalogue and a veto's budgets."""
    surface = registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(), metrics=Metrics(),
        room=Room(platform="signal", conversation_id="g1", roster_source=None,
                  persons=_FakePersons()), **asked)
    held = [surface.shelf.get(name) for name in surface.shelf.names()]
    specs = [(t.tool_name, t.tool_spec) for t in (*surface.tools, *held) if t is not None]
    return specs, surface.prompt_catalogue, list(registry.budgets().items())


def _without(pairs: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    return [(name, told) for name, told in pairs if name not in TOOLS]


@pytest.mark.parametrize("asked", PASSES.values(), ids=PASSES)
def test_no_pass_hears_of_cards_while_cards_are_off(asked):
    told = _told(_registry(None), **asked)
    assert "draft" not in " ".join((str([name for name, _ in told[0]]), told[1], str(told[2])))
    assert told == _told(ToolRegistry(), **asked)


@pytest.mark.parametrize("asked", PASSES.values(), ids=PASSES)
def test_turning_cards_on_adds_its_tools_to_a_called_turn_and_changes_no_other(asked):
    off, on = _told(_registry(None), **asked), _told(_registry(object()), **asked)
    called = asked.get("engagement", False) and not asked.get("fire_turn", False)
    assert [name for name, _ in on[0]].count("offer_create") == called
    assert _without(on[0]) == off[0]
    lines = [line for line in on[1].splitlines() if not any(tool in line for tool in TOOLS)]
    assert lines == off[1].splitlines()
    assert _without(on[2]) == off[2]


def test_cards_are_off_until_set_and_need_the_door_that_serves_them():
    assert CardsConfig().enabled is False
    check_cards(CardsConfig(), public_api=False)
    check_cards(CardsConfig(enabled=True), public_api=True)
    with pytest.raises(ValueError, match=r"api\.public"):
        check_cards(CardsConfig(enabled=True), public_api=False)
