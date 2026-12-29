"""`build_tools` forwards every grouped and flat collaborator argument to `build_tool_specs`.

`build_tools` and `build_tool_specs` share one grouped dependency schema backed by
`ToolDeps`, `TurnDeps`, and `ToolCollaborators`. Every declared parameter must
forward intact, and unknown keywords must fail closed with `TypeError`.
"""

from __future__ import annotations

import ast
import inspect
from types import SimpleNamespace

import pytest

from nora.agent import tools as tools_module
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    COLLABORATOR_FIELD_ROUTES,
    COLLABORATOR_GROUPS,
    TURN_FIELDS,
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
    assert has_splat, "`build_tools` must forward `**kwargs` to `build_tool_specs`"


def test_the_two_signatures_have_not_drifted_apart() -> None:
    """Both wrappers accept the exact same grouped dependency surface and reject unknown kwargs."""
    assert _kwonly("build_tools") == _kwonly("build_tool_specs")
    assert len(ToolDeps.declared_field_names()) > 80
    assert set(COLLABORATOR_GROUPS) == {
        "media", "computer", "location", "memory", "social_web", "conversation", "runtime",
    }
    assert TURN_FIELDS.isdisjoint(COLLABORATOR_FIELD_ROUTES)


def test_grouped_and_flat_builders_reject_unknown_arguments_and_round_trip() -> None:
    """Unknown keywords fail closed; grouped bundles and flat kwargs construct identical deps."""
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
    grouped = ToolDeps(
        turn=TurnDeps(
            store=None, conversation_id="g1", conversation_type="group",
            persons=None, deliverer=None, metrics=None, room=room,
        ),
        collaborators=ToolCollaborators(**sentinels),
    )
    flat = ToolDeps.from_kwargs(
        store=None, conversation_id="g1", conversation_type="group",
        persons=None, deliverer=None, metrics=None, room=room,
        google_account="nora@example.test",
        artifact_link_base="https://portal.example.test",
        geocoder=sentinels["location"].geocoder,
        graph_retrieval=sentinels["memory"].graph_retrieval,
        search_source=sentinels["social_web"].search_source,
        observations=sentinels["conversation"].observations,
        display_name="Nora",
    )
    assert grouped.google_account == flat.google_account == "nora@example.test"
    assert grouped.artifact_link_base == flat.artifact_link_base == "https://portal.example.test"
    assert grouped.geocoder is flat.geocoder
    assert grouped.graph_retrieval is flat.graph_retrieval
    assert grouped.search_source is flat.search_source
    assert grouped.observations is flat.observations
    assert grouped.display_name == flat.display_name == "Nora"

    with pytest.raises(TypeError, match="unexpected tool collaborator"):
        ToolRegistry(not_a_real_tool_dep=True)
    with pytest.raises(TypeError, match="unexpected tool collaborator"):
        tools_module.build_tools(
            store=None, conversation_id="g1", conversation_type="group",
            persons=None, deliverer=None, metrics=None, room=room,
            not_a_real_tool_dep=True,
        )
