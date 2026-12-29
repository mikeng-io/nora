"""Assemble tools from area adapters. Strands takes tool and parameter descriptions from callable
docstrings. Bind the conversation in the closure so the model never guesses it. Count failures where
they remain distinct from empty results. Share the registry budget map so declared costs and guard
limits agree."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from typing import Any

from nora.agent.catalog.groups import GRAPH_TOOLS
from nora.agent.catalog.surface import _apply_link_owners
from nora.agent.ports import ToolSpec, adapt
from nora.agent.runtime_tools import build as _runtime_build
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
from nora.agent.turn_recording import in_room

_AREAS = (
    "nora.location",
    "nora.people",
    "nora.conversation",
    "nora.memory",
    "nora.media",
    "nora.documents",
    "nora.social",
    "nora.voice",
    "nora.computer",
    "nora.subagents",
)
_ORDER = [
    "clock_read",
    "math_run",
    "route_search",
    "place_read",
    "place_list",
    "location_read",
    "location_query",
    "routine_read",
    "activity_read",
    "activity_query",
    "transcript_search",
    "transcript_read",
    "room_list",
    "poll_list",
    "poll_read",
    "poll_create",
    "poll_vote",
    "observation_query",
    "social_read",
    "member_list",
    "member_search",
    "member_update",
    "recognition_cancel",
    "graph_search",
    "graph_read",
    "graph_commit",
    "media_fetch",
    "file_fetch",
    "image_create",
    "video_create",
    "media_search",
    "document_publish",
    "document_read",
    "document_list",
    "document_revise",
    "document_set_status",
    "web_search",
    "web_fetch",
    "social_fetch",
    "social_search",
    "social_engage",
    "social_relation",
    "music_play",
    "music_cancel",
    "music_update",
    "music_read",
    "graph_dispute",
    "computer_run",
    "computer_read",
    "computer_write",
    "computer_edit",
    "computer_export",
    "computer_import",
    "computer_session_list",
    "web_browse",
    "computer_capture",
    "computer_cancel",
    "version_list",
    "version_read",
    "message_send",
    "gif_search",
    "draft_create",
    "offer_create",
    "subagent_create",
    "subagent_list",
    "subagent_read",
    "subagent_cancel",
    "checkpoint_update",
    "tool_load",
]


def _resolve_deps(
    *,
    deps: ToolDeps | None,
    turn: TurnDeps | None,
    collaborators: ToolCollaborators | None,
    media: MediaDeps | None,
    computer_deps: ComputerDeps | None,
    location: LocationDeps | None,
    memory: MemoryDeps | None,
    social_web: SocialWebDeps | None,
    conversation: ConversationDeps | None,
    runtime: RuntimeDeps | None,
    flat: dict[str, Any],
) -> ToolDeps:
    """Resolve explicit `ToolDeps`, grouped bundles or flat kwargs into one `ToolDeps`."""
    if deps is not None:
        extras = [
            name for name, value in (
                ("turn", turn), ("collaborators", collaborators), ("media", media),
                ("computer_deps", computer_deps), ("location", location), ("memory", memory),
                ("social_web", social_web), ("conversation", conversation), ("runtime", runtime),
            )
            if value is not None
        ] + sorted(flat)
        if extras:
            raise TypeError(
                f"cannot pass both deps and additional argument(s): {', '.join(extras)}"
            )
        return deps
    return ToolDeps.from_kwargs(
        turn=turn,
        collaborators=collaborators,
        media=media,
        computer_deps=computer_deps,
        location=location,
        memory=memory,
        social_web=social_web,
        conversation=conversation,
        runtime=runtime,
        **flat,
    )


def build_tool_specs(
    *,
    deps: ToolDeps | None = None,
    turn: TurnDeps | None = None,
    collaborators: ToolCollaborators | None = None,
    media: MediaDeps | None = None,
    computer_deps: ComputerDeps | None = None,
    location: LocationDeps | None = None,
    memory: MemoryDeps | None = None,
    social_web: SocialWebDeps | None = None,
    conversation: ConversationDeps | None = None,
    runtime: RuntimeDeps | None = None,
    # The enabled plugins' tools: `(plugin, sources)`, each building its declared specs.
    plugins: Sequence[tuple[Any, Any]] = (),
    **kwargs: Any,
) -> tuple[ToolSpec, ...]:
    """Build native specs closed over one turn's collaborators.

    transcript and lookup_window are the shown and quote-read windows; transcript_search
    instead reads recorded history through the scoped graph reader."""
    resolved = _resolve_deps(
        deps=deps,
        turn=turn,
        collaborators=collaborators,
        media=media,
        computer_deps=computer_deps,
        location=location,
        memory=memory,
        social_web=social_web,
        conversation=conversation,
        runtime=runtime,
        flat=kwargs,
    )
    built: dict[str, ToolSpec] = {}
    for spec in _runtime_build(resolved):
        built[spec.name] = spec
    for area in _AREAS:
        _wire = importlib.import_module(area).wire
        for spec in _wire.tool_specs(resolved):
            built[spec.name] = spec
    order = _with_plugins(built, plugins, resolved)
    if set(built) != set(order):
        raise RuntimeError(
            f"tool surface drifted: missing {sorted(set(order) - set(built))} "
            f"extra {sorted(set(built) - set(order))}"
        )
    specs = tuple(built[n] for n in order)
    return _apply_link_owners(
        tuple(
            (
                in_room(
                    spec,
                    platform=resolved.room.platform,
                    conversation_id=resolved.bound_conversation_id,
                )
                if resolved.room is not None
                else spec
            )
            for spec in specs
            if _on_surface(spec.name, resolved)
        ),
        metrics=resolved.metrics,
        unwired=resolved.unwired_owners,
    )


def _with_plugins(built: dict, plugins: Sequence[tuple[Any, Any]], deps: ToolDeps) -> list[str]:
    """Add each plugin's specs to `built`; its tools join the order before the loader, last."""
    # A spec the plugin did not declare, or a name already built, would replace core's tool or
    # another plugin's.
    from nora.agent.plugins import PluginError

    order = list(_ORDER)
    for plugin, sources in plugins:
        for spec in plugin.tool_specs(deps, sources):
            if spec.name not in plugin.tools or spec.name in built:
                raise PluginError(f"plugin {plugin.name!r} built tool {spec.name!r}, which it "
                                  "does not declare or which is already on the surface")
            built[spec.name] = spec
        order[-1:-1] = list(plugin.tools)
    return order


def _on_surface(name: str, deps: ToolDeps) -> bool:
    if name == "graph_commit":
        return deps.all_memory_surfaces or deps.intention_admission is not None
    return (deps.all_memory_surfaces or deps.graph_retrieval is not None
            or name not in GRAPH_TOOLS)


def build_tools(
    *,
    deps: ToolDeps | None = None,
    turn: TurnDeps | None = None,
    collaborators: ToolCollaborators | None = None,
    media: MediaDeps | None = None,
    computer_deps: ComputerDeps | None = None,
    location: LocationDeps | None = None,
    memory: MemoryDeps | None = None,
    social_web: SocialWebDeps | None = None,
    conversation: ConversationDeps | None = None,
    runtime: RuntimeDeps | None = None,
    plugins: Sequence[tuple[Any, Any]] = (),
    **kwargs: Any,
) -> list[Any]:
    """Adapt native specs to Strands, deriving missing descriptions/schemas from callables."""
    specs = build_tool_specs(
        deps=deps,
        turn=turn,
        collaborators=collaborators,
        media=media,
        computer_deps=computer_deps,
        location=location,
        memory=memory,
        social_web=social_web,
        conversation=conversation,
        runtime=runtime,
        plugins=plugins,
        **kwargs,
    )
    return [adapt(spec) for spec in specs]
