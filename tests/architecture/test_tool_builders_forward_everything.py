"""`build_tools` forwards every argument to `build_tool_specs` using grouped tool bundles.

`ToolDeps`, `ToolRegistry`, `build_tool_specs`, and `build_tools` accept only the canonical
grouped dataclasses (`TurnDeps`, `ToolCollaborators`, and per-area bundles). Legacy flat
kwargs, alias names, and private flat-attribute access on `ToolRegistry` must fail closed.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import fields
from types import SimpleNamespace

import pytest

from nora.agent import tools as tools_module
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from tests.builders import HONG_KONG


def _kwonly(name: str) -> set[str]:
    tree = ast.parse(inspect.getsource(tools_module))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return {a.arg for a in node.args.kwonlyargs}
    raise AssertionError(f"{name} not found")


def _forwarded_from_build_tools() -> tuple[set[str], bool]:
    """Return `(named keywords, forwards **kwargs)` passed to `build_tool_specs`."""
    tree = ast.parse(inspect.getsource(tools_module))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == "build_tools"):
            continue
        for call in ast.walk(node):
            if (isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Name)
                    and call.func.id == "build_tool_specs"):
                named = {kw.arg for kw in call.keywords if kw.arg}
                has_splat = any(kw.arg is None for kw in call.keywords)
                return named, has_splat
    raise AssertionError("build_tools does not call build_tool_specs")


def test_build_tools_forwards_every_parameter_it_accepts() -> None:
    accepted = _kwonly("build_tools")
    forwarded, has_splat = _forwarded_from_build_tools()

    dropped = accepted - forwarded
    assert not dropped, (
        f"`build_tools` accepts {sorted(dropped)} and never passes them on to `build_tool_specs`."
    )
    assert not has_splat, "`build_tools` must not forward `**kwargs`"


def test_the_two_signatures_have_not_drifted_apart() -> None:
    """Both wrappers accept only the canonical grouped dependency surface."""
    assert _kwonly("build_tools") == _kwonly("build_tool_specs") == {"deps", "plugins"}
    assert len(ToolDeps.declared_field_names()) > 80
    sample = ToolCollaborators()
    group_names = {f.name for f in fields(sample)}
    assert group_names == {
        "media", "computer", "location", "memory", "social_web", "conversation", "runtime",
    }
    turn_fields = [f.name for f in fields(TurnDeps)]
    collab_fields = [
        f.name for g in group_names for f in fields(getattr(sample, g))
    ]
    all_fields = turn_fields + collab_fields + [f.name for f in fields(ToolDeps)]
    assert len(all_fields) == len(set(all_fields))


def test_grouped_builders_preserve_bundles_and_reject_flat_kwargs_and_attrs() -> None:
    """Legacy flat kwargs, aliases, unknown kwargs, and registry flat attrs fail closed."""
    room = SimpleNamespace(platform="discord", conversation_id="g1", tagger=None)
    sentinels = {
        "media": MediaDeps(google_account="nora@example.test"),
        "computer": ComputerDeps(artifact_link_base="https://portal.example.test"),
        "location": LocationDeps(geocoder=object()),
        "memory": MemoryDeps(graph_retrieval=object()),
        "social_web": SocialWebDeps(search_source=object()),
        "conversation": ConversationDeps(observations=object()),
        "runtime": RuntimeDeps(display_name="Nora"),
    }
    deps = ToolDeps(
        zone=HONG_KONG,
        turn=TurnDeps(
            store=None, conversation_id="g1", conversation_type="group",
            persons=None, deliverer=None, metrics=None, room=room,
        ),
        collaborators=ToolCollaborators(**sentinels),
    )
    assert deps.google_account == "nora@example.test"
    assert deps.artifact_link_base == "https://portal.example.test"
    assert deps.geocoder is sentinels["location"].geocoder
    assert deps.graph_retrieval is sentinels["memory"].graph_retrieval
    assert deps.search_source is sentinels["social_web"].search_source
    assert deps.observations is sentinels["conversation"].observations
    assert deps.display_name == "Nora"

    registry = ToolRegistry(zone=HONG_KONG, collaborators=ToolCollaborators(**sentinels))
    assert not hasattr(registry, "_search")
    assert not hasattr(registry, "_search_source")
    assert not hasattr(ToolDeps, "from_kwargs")
    with pytest.raises(AttributeError):
        _ = registry._geocoder
    with pytest.raises(TypeError):
        ToolRegistry(zone=HONG_KONG, not_a_real_tool_dep=True)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ToolRegistry(zone=HONG_KONG, display_name="Nora")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ToolRegistry(zone=HONG_KONG, route=object())  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ToolDeps(zone=HONG_KONG, display_name="Nora")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        tools_module.build_tools(
            store=None, conversation_id="g1", conversation_type="group",
            persons=None, deliverer=None, metrics=None, room=room,
        )  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        tools_module.build_tool_specs(
            store=None, conversation_id="g1", conversation_type="group",
            persons=None, deliverer=None, metrics=None, room=room,
        )  # type: ignore[call-arg]
