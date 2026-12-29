"""Build native tools and their guard budgets from the same catalog."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from copy import copy
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from strands.tools.decorator import FunctionToolMetadata

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import (
    CARD_TOOLS,
    COMPUTER_TOOLS,
    DOCUMENT_TOOLS,
    GRAPH_PASS_TOOLS,
    HOT_TOOLS,
    LOADER_TOOL,
    NATIVE_TOOL_BUDGETS,
    SOCIAL_ACTION_TOOLS,
    SUBAGENT_TOOLS,
    VIDEO_TOOLS,
    hot_tools,
    tool_names,
)
from nora.agent.plugins import Plugin, extend_catalogue
from nora.agent.tool_deps import (
    COLLABORATOR_FIELD_ROUTES,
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
    collaborators_from_kwargs,
)
from nora.agent.toolkit.clock import utc_now
from nora.agent.tools import build_tool_specs
from nora.infra.social.policy import LiveReadBudget

from ..domain.lineage import PORTAL
from ..domain.models import TranscriptRow
from ..domain.ports import MediaDescriptionStore
from ..infra.version import VersionManifest
from ..infra.vision import VisionCache
from .computer_ctx import computer_is_ready, room_computer_scope
from .links import LinkCarry
from .mcp import McpToolGroup, aggregate_budgeted_tools
from .ports import ToolSpec, adapt
from .room import Room
from .shelf_hook import ShelfLoader
from .surface import (
    ToolScope,
    ToolShelf,
    ToolSurface,
    proactive_room_tools,
    withheld_social_actions,
)

log = logging.getLogger("nora.agent.registry")

# Exclude Strands-injected names from model argument checks. tool_context is fixed because the
# adapter always passes context=True for that parameter.
_SPECIAL_TOOL_PARAMS: frozenset[str] = frozenset({"self", "cls", "agent", "tool_context"})

# Short constructor names accepted alongside the canonical per-area dataclass fields.
_REGISTRY_ALIASES: Mapping[str, str] = {
    "route": "route_source",
    "vision": "vision_source",
    "blobs": "blob_store",
    "search": "search_source",
    "fetch": "fetch_source",
    "social": "social_source",
    "presence": "presence_source",
    "circles": "presence_circles",
    "giphy": "giphy_source",
    "reaction": "reaction_picker",
}

_REGISTRY_ATTR_MAP: Mapping[str, tuple[str, str]] = {
    **{f"_{name}": route for name, route in COLLABORATOR_FIELD_ROUTES.items()},
    **{f"_{alias}": COLLABORATOR_FIELD_ROUTES[target]
       for alias, target in _REGISTRY_ALIASES.items()},
}


def _opening(description: str) -> str:
    """Unwrap the first paragraph because it declares what the tool does and when to use it."""
    unwrapped = " ".join(description.strip().split("\n\n")[0].split())
    return unwrapped.rstrip(".")


def _normalize_collaborators(
    collabs: ToolCollaborators, *, descriptions: MediaDescriptionStore | None,
) -> ToolCollaborators:
    """Copy map values, wire shared VisionCache and apply process-level defaults."""
    media = collabs.media
    # Share descriptions by content hash across turns; None keeps the cache memory-only.
    vision_cache = media.vision_cache if media.vision_cache is not None else VisionCache(
        store=descriptions
    )
    # Pass resolved model maps as copies so configuration objects stay outside the agent layer.
    normalized_media = replace(
        media,
        vision_cache=vision_cache,
        describe_models=dict(media.describe_models or {}),
        describe_providers=dict(media.describe_providers or {}),
        describe_max_bytes=dict(media.describe_max_bytes or {}),
    )
    runtime = collabs.runtime
    # One immutable snapshot for running identity and shipped release history.
    normalized_runtime = replace(
        runtime,
        clock=runtime.clock if runtime.clock is not None else utc_now,
        versions=runtime.versions if runtime.versions is not None else VersionManifest(),
    )
    return replace(collabs, media=normalized_media, runtime=normalized_runtime)


def _compute_withheld(collabs: ToolCollaborators) -> frozenset[str]:
    """Omit tools whose required collaborators are unwired from every surface."""
    media = collabs.media
    comp = collabs.computer
    mem = collabs.memory
    social = collabs.social_web
    conv = collabs.conversation
    rt = collabs.runtime
    return (
        (frozenset() if social.social_items is not None else frozenset({"social_read"}))
        | (frozenset() if social.social_actions is not None else SOCIAL_ACTION_TOOLS)
        | (frozenset() if conv.observations is not None
           else frozenset({"poll_list", "poll_read", "poll_vote", "observation_query"}))
        | (frozenset() if comp.computer is not None else COMPUTER_TOOLS)
        | (frozenset() if comp.browser is not None and comp.computer_admission is not None
           and comp.browser_manager is not None else frozenset({"web_browse"}))
        | {f"computer_{tool}" for tool, of in (
            ("capture", comp.browser_manager),
            ("cancel", comp.computer_admission),
            ("session_list", comp.computer_sessions),
        ) if of is None}
        | (frozenset() if conv.documents is not None else DOCUMENT_TOOLS)
        | (frozenset() if rt.subagent is not None else SUBAGENT_TOOLS)
        | (frozenset() if media.video is not None else VIDEO_TOOLS)
        | ({"graph_search", "graph_read"} if mem.graph_retrieval is None else set())
        | ({"recognition_cancel"} if mem.recognition_off is None else set())
        | (CARD_TOOLS if conv.relay is None or conv.relay.drafts is None else frozenset())
        | GRAPH_PASS_TOOLS
        | ({"graph_dispute"} if mem.memory_intake is None else set())
    )


class ToolRegistry:
    """Keep tools and budgets together. Share process-wide clients so each tag can reuse expensive
    daily catalogues."""

    def __init__(
        self,
        *,
        collaborators: ToolCollaborators | None = None,
        media: MediaDeps | None = None,
        computer_deps: ComputerDeps | None = None,
        location: LocationDeps | None = None,
        memory: MemoryDeps | None = None,
        social_web: SocialWebDeps | None = None,
        conversation: ConversationDeps | None = None,
        runtime: RuntimeDeps | None = None,
        # The enabled plugins' tools, `(plugin, sources)` (`nora.app.plugins.plugin_tools`).
        plugins: Sequence[tuple[Plugin, Any]] = (),
        descriptions: MediaDescriptionStore | None = None,
        # Budget, specification and execution all use the caller's same MCP allowlist.
        mcp_tools: Mapping[str, McpToolGroup] | None = None,
        mcp_act_envelope: Any = None,
        budget_overrides: Mapping[str, int] | None = None,
        **kwargs: Any,
    ) -> None:
        raw = collaborators_from_kwargs(
            collaborators=collaborators,
            media=media,
            computer_deps=computer_deps,
            location=location,
            memory=memory,
            social_web=social_web,
            conversation=conversation,
            runtime=runtime,
            aliases=_REGISTRY_ALIASES,
            **kwargs,
        )
        deps = _normalize_collaborators(raw, descriptions=descriptions)
        super().__setattr__("_deps", deps)
        self._budget_overrides = dict(budget_overrides or {})
        self._withheld = _compute_withheld(deps)
        self._plugins = tuple(plugins)
        for plugin, _sources in self._plugins:
            extend_catalogue(plugin)
        self._mcp_tools = dict(mcp_tools) if mcp_tools is not None else {}
        self._mcp_act_envelope = mcp_act_envelope
        # Memoize process-lifetime descriptions and parameter names once computed.
        self._described: dict[str, str] | None = None
        self._param_names: dict[str, frozenset[str]] | None = None
        if self._plugins:
            # Build the surface once now, so a plugin that emits a tool it may not stops startup.
            self.tool_param_names()

    def __getattr__(self, name: str) -> Any:
        route = _REGISTRY_ATTR_MAP.get(name)
        if route is None:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")
        deps = self.__dict__.get("_deps")
        if deps is None:
            raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")
        group_name, field_name = route
        return getattr(getattr(deps, group_name), field_name)

    def __setattr__(self, name: str, value: Any) -> None:
        route = _REGISTRY_ATTR_MAP.get(name)
        if route is not None:
            group_name, field_name = route
            deps = self.__dict__["_deps"]
            group = getattr(deps, group_name)
            super().__setattr__(
                "_deps",
                replace(deps, **{group_name: replace(group, **{field_name: value})}),
            )
            return
        super().__setattr__(name, value)

    def budgets(self, *, allowed_mcp: frozenset[str] = frozenset()) -> Mapping[str, int]:
        """Admit only allowed MCP budgets because guard vetoes show the model every key."""
        budgets = dict(NATIVE_TOOL_BUDGETS)
        # Overlay explicit overrides so unspecified tools retain their catalog budgets.
        budgets.update(self._budget_overrides)
        for name in CARD_TOOLS & self._withheld:
            del budgets[name]  # a veto shows the model every key
        for name in allowed_mcp:
            group = self._mcp_tools.get(name)
            if group is None:
                continue
            for tool in group.tools:
                budgets[tool.tool_name] = group.budget
        return budgets

    def terminal_tools(self) -> frozenset[str]:
        """Derive terminal verbs from the same declarations as budgets. With tool choice required,
        the guard must cancel the next pass to end a turn."""
        return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.terminal)

    def cacheable_tools(self) -> frozenset[str]:
        """Identify successful results eligible for the graph log."""
        return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.cacheable)

    def with_clock(self, clock: Callable[[], datetime]) -> ToolRegistry:
        """This registry with the one injected clock swapped, for an occasion whose reads see a
        fixed instant (the historical lane's evidence time): reads as of it, no live refresh."""
        scoped = copy(self)
        scoped._deps = replace(
            self._deps,
            runtime=replace(self._deps.runtime, clock=clock, historical=True),
            location=replace(self._deps.location, refresher=None),
        )
        return scoped

    def for_talk(self) -> ToolRegistry:
        """This registry for a live pass and for what a voice asked of it: where somebody is is
        read from the record, because a fresh reading rings their phone and takes long."""
        scoped = copy(self)
        scoped._deps = replace(
            self._deps,
            location=replace(self._deps.location, refresher=None),
        )
        return scoped

    def withheld_tools(self) -> frozenset[str]:
        """Omit unwired reads and inactive memory tools consistently across occasions."""
        return self._withheld

    async def proactive_room_tools(
        self, *, platform: str, conversation_id: str, conversation_type: str,
        proactive: bool, now: datetime,
    ) -> tuple[str, ...]:
        """The acts a proactive pass could take in one room as its permits and budgets stand."""
        comp, media, rt = self._deps.computer, self._deps.media, self._deps.runtime
        unit_for = rt.unit_for
        scope = room_computer_scope(
            comp.computer_scope_for,
            lambda: unit_for(platform, conversation_id) if unit_for is not None else None,
            platform, conversation_id, conversation_type,
        )
        return await proactive_room_tools(
            platform=platform, conversation_id=conversation_id, proactive=proactive, now=now,
            withheld=self._withheld, social_actions=self._deps.social_web.social_actions,
            social_action_tools=SOCIAL_ACTION_TOOLS, image_generator=media.image_generator,
            computer_ready=computer_is_ready(
                scope, comp.computer, comp.computer_events, media.blob_store),
        )

    def read_only_tools(self) -> frozenset[str]:
        """Derive the read-only ceiling from tool effects because configuration must never let
        unattended research act."""
        return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.read_only)

    def tool_names(self) -> tuple[str, ...]:
        """Supply names to the doctrine gate without reversing the import boundary."""
        return tool_names()

    def _digest_lines(
        self, names: Iterable[str], *, hot: Container[str] = frozenset()
    ) -> list[str]:
        """Format `- name — first sentence`, one sorted line per name."""
        described = self._descriptions()
        lines = []
        for name in sorted(names):
            mark = "*" if name in hot else "-"
            first = _opening(described.get(name, ""))
            lines.append(f"{mark} {name} — {first}" if first else f"{mark} {name}")
        return lines

    def tool_catalogue(self, *, hot: Container[str] = HOT_TOOLS) -> str:
        """Index each tool by its opening paragraph so selection does not require a full schema."""
        names = set(self.tool_names()) - {LOADER_TOOL}
        return "\n".join(self._digest_lines(names, hot=hot))

    def _descriptions(self) -> Mapping[str, str]:
        """Cache model-facing descriptions for the life of the loaded code."""
        if self._described is None:
            self._described = {
                entry["name"]: str(entry.get("description") or "")
                for entry in self.catalog()
            }
        return self._described

    def catalog(self) -> tuple[dict, ...]:
        """Expose live tool metadata to the portal without importing Strands there. Keep declared
        fields when an individual description cannot be read."""
        catalog = []
        for spec in self._introspection_specs():
            declared = NATIVE_TOOLS[spec.name]
            entry: dict = {
                "name": spec.name,
                **{name: getattr(declared, name) for name in (
                    "budget", "tool_class", "terminal", "time_shiftable", "source_tier",
                    "cacheable", "read_only", "side_effect_state", "idempotency", "retry",
                    "output_contract",
                )},
            }
            try:
                metadata = FunctionToolMetadata(spec.call).extract_metadata()
                description = metadata.get("description")
                if description:
                    entry["description"] = description
            except Exception:
                log.exception("could not introspect tool %s for the catalog", spec.name)
            catalog.append(entry)
        return tuple(sorted(catalog, key=lambda entry: entry["name"]))

    def _introspection_specs(self) -> tuple[ToolSpec, ...]:
        """Build uninvoked native callables for both portal descriptions and guard signatures."""
        turn = TurnDeps(
            store=None,
            conversation_id="catalog",
            conversation_type="group",
            persons=None,
            deliverer=None,
            metrics=None,
            room=self._catalog_room(),
            # Include platform-specific tools because the catalog covers the deployment across
            # rooms.
            dream_adaptor="catalog",
            question="",
            context_window=40,
        )
        collaborators = ToolCollaborators(
            # Supply the real generator so image_create states the deployed reference limit.
            media=MediaDeps(image_generator=self._deps.media.image_generator),
            # Supply the real social router so social_fetch/social_search name connected networks.
            social_web=SocialWebDeps(social_source=self._deps.social_web.social_source),
            # Inspect both memory surfaces so the argument table covers either deployment choice.
            memory=MemoryDeps(all_memory_surfaces=True),
            runtime=RuntimeDeps(
                display_name=self._deps.runtime.display_name,
                content_checks=self._deps.runtime.content_checks,
            ),
        )
        return build_tool_specs(
            deps=ToolDeps(turn=turn, collaborators=collaborators),
            plugins=self._plugins,
        )

    @property
    def content_checks(self) -> bool:
        return self._deps.runtime.content_checks

    @property
    def video_chunk_seconds(self) -> int:
        """Share the automatic video cutoff between Instagram tools and public summons."""
        return self._deps.media.video_chunk_seconds

    def param_names_in(self, platform: str) -> Mapping[str, frozenset[str]]:
        """The accepted names of a called turn there: in the portal `message_send` takes a card."""
        names = self.tool_param_names()
        if self._deps.conversation.cards is None or platform != PORTAL:
            return names
        return {**names, "message_send": names["message_send"] | {"card"}}

    def tool_param_names(self) -> Mapping[str, frozenset[str]]:
        """Derive accepted names from signatures and exclude SDK-injected parameters. Missing
        entries leave the guard without enough evidence to veto."""
        if self._param_names is None:
            names: dict[str, frozenset[str]] = {}
            for spec in self._introspection_specs():
                try:
                    params = inspect.signature(spec.call).parameters
                except (TypeError, ValueError):
                    # Isolate introspection failures so one unreadable tool cannot hide other
                    # signatures.
                    log.exception(
                        "could not introspect tool %s for tool_param_names", spec.name)
                    continue
                names[spec.name] = frozenset(
                    name for name in params if name not in _SPECIAL_TOOL_PARAMS
                )
            for name in CARD_TOOLS & self._withheld:
                names.pop(name, None)  # it has no budget either, so the guard knows none of it
            self._param_names = names
        return self._param_names

    @staticmethod
    def _catalog_room() -> Any:
        """Supply only room attributes needed to build uninvoked tool specs."""
        return SimpleNamespace(
            # Use Discord so the deployment catalog includes platform-specific tools.
            platform="discord", conversation_id="catalog", tagger=None,
        )

    def specs(
        self,
        *,
        store: Any,
        conversation_id: str,
        conversation_type: str,
        persons: Any,
        deliverer: Any,
        metrics: Any,
        room: Room,
        question: str = "",
        context_window: int = 40,
        transcript: tuple[TranscriptRow, ...] | None = None,
        lookup_window: tuple[TranscriptRow, ...] | None = None,
        fire_turn: bool = False,
        relay_turn: bool = False,
        location_trusted: bool = False,
        links: LinkCarry | None = None,
        supplied_unit: str | None = None,
        dream_adaptor: str = "",
        social_budget: LiveReadBudget | None = None,
        subagent_job: str = "",
        checkpoint_sink: Any = None,
        grant: frozenset[str] | None = None,
        shelf: ToolShelf | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        message: Any = None,
        engagement: bool = False,
        commit_intentions: bool | None = None,
    ) -> tuple[ToolSpec, ...]:
        """Build room-bound tool specs before Strands adaptation."""
        turn = TurnDeps(
            store=store,
            conversation_id=conversation_id,
            conversation_type=conversation_type,
            persons=persons,
            deliverer=deliverer,
            metrics=metrics,
            room=room,
            question=question,
            context_window=context_window,
            transcript=transcript,
            lookup_window=lookup_window,
            fire_turn=fire_turn,
            relay_turn=relay_turn,
            location_trusted=location_trusted,
            links=links,
            supplied_unit=supplied_unit,
            dream_adaptor=dream_adaptor,
            social_budget=social_budget,
            subagent_job=subagent_job,
            checkpoint_sink=checkpoint_sink,
            grant=grant,
            shelf=shelf,
            on_rows=on_rows,
            message=message,
        )
        mem = self._deps.memory
        turn_memory = replace(
            mem,
            graph_retrieval=(
                mem.engagement_graph_retrieval if engagement else mem.graph_retrieval
            ),
            intention_admission=(
                mem.intention_admission
                if (engagement if commit_intentions is None else commit_intentions)
                else None
            ),
        )
        return build_tool_specs(
            deps=ToolDeps(turn=turn, collaborators=replace(self._deps, memory=turn_memory)),
            plugins=self._plugins,
        )

    def build(
        self,
        *,
        store: Any,
        conversation_id: str,
        conversation_type: str,
        persons: Any,
        deliverer: Any,
        metrics: Any,
        room: Room,
        question: str = "",
        context_window: int = 40,
        transcript: tuple[TranscriptRow, ...] | None = None,
        lookup_window: tuple[TranscriptRow, ...] | None = None,
        fire_turn: bool = False,
        allowed_mcp: frozenset[str] = frozenset(),
        location_trusted: bool = False,
        links: LinkCarry | None = None,
        supplied_unit: str | None = None,
        dream_adaptor: str = "",
        social_budget: LiveReadBudget | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        message: Any = None,
    ) -> list[Any]:
        """Return only the tools from the same surface production loops use."""
        return self.surface(
            store=store, conversation_id=conversation_id, conversation_type=conversation_type,
            persons=persons, deliverer=deliverer, metrics=metrics,
            room=room, question=question, context_window=context_window,
            transcript=transcript, lookup_window=lookup_window,
            fire_turn=fire_turn, allowed_mcp=allowed_mcp,
            location_trusted=location_trusted, links=links,
            supplied_unit=supplied_unit, dream_adaptor=dream_adaptor, social_budget=social_budget,
            on_rows=on_rows, message=message,
        ).tools

    def surface(
        self,
        *,
        store: Any,
        conversation_id: str,
        conversation_type: str,
        persons: Any,
        deliverer: Any,
        metrics: Any,
        room: Room,
        question: str = "",
        context_window: int = 40,
        transcript: tuple[TranscriptRow, ...] | None = None,
        lookup_window: tuple[TranscriptRow, ...] | None = None,
        fire_turn: bool = False,
        relay_turn: bool = False,
        allowed_mcp: frozenset[str] = frozenset(),
        location_trusted: bool = False,
        links: LinkCarry | None = None,
        supplied_unit: str | None = None,
        dream_adaptor: str = "",
        social_budget: LiveReadBudget | None = None,
        subagent_job: str = "",
        checkpoint_sink: Any = None,
        grant: frozenset[str] | None = None,
        on_rows: Callable[[Sequence[TranscriptRow]], None] | None = None,
        defer: bool = False,
        occasion: str | None = None,
        message: Any = None,
        engagement: bool = False,
        commit_intentions: bool | None = None,
        live: bool = False,
    ) -> ToolSurface:
        """Build the resident tools, deferred shelf and catalogue from one admitted set."""
        if commit_intentions is None:
            commit_intentions = engagement and not live
        music = self._deps.conversation.music
        social_actions = self._deps.social_web.social_actions
        scope = ToolScope(
            platform=None if room is None else room.platform,
            dreamer=bool(dream_adaptor), grant=grant,
            tag_turn=not (fire_turn or dream_adaptor or subagent_job),
            worker=bool(subagent_job), engagement=engagement,
            proactive_social_engage=bool(
                getattr(social_actions, "proactive_like_enabled", False)
            ),
            group_music=music is not None and music.group is not None,
            live=live,
        )
        shelf = ToolShelf()
        specs = self.specs(
            store=store, conversation_id=conversation_id, conversation_type=conversation_type,
            persons=persons, deliverer=deliverer, metrics=metrics,
            room=room, question=question, context_window=context_window,
            transcript=transcript, lookup_window=lookup_window,
            fire_turn=fire_turn, relay_turn=relay_turn,
            location_trusted=location_trusted, links=links,
            supplied_unit=supplied_unit, dream_adaptor=dream_adaptor, social_budget=social_budget,
            subagent_job=subagent_job, checkpoint_sink=checkpoint_sink,
            grant=grant, shelf=shelf, on_rows=on_rows, message=message, engagement=engagement,
            commit_intentions=commit_intentions,
        )
        withheld = self._withheld | withheld_social_actions(
            social_actions, subagent_job=subagent_job, dream_adaptor=dream_adaptor, room=room,
            fire_turn=fire_turn, conversation_id=conversation_id, names=SOCIAL_ACTION_TOOLS,
        )
        if engagement and self._deps.memory.engagement_graph_retrieval is not None:
            withheld = withheld - {"graph_search", "graph_read"}
        if commit_intentions and self._deps.memory.intention_admission is not None:
            withheld = withheld - {"graph_commit"}
        loader = next(spec for spec in specs if spec.name == LOADER_TOOL)
        admitted = [
            s for s in specs
            if s.name != LOADER_TOOL and scope.admits(s.name) and s.name not in withheld
        ]
        hot = hot_tools(occasion)
        resident = [spec for spec in admitted if not defer or spec.name in hot]
        shelf.stock({
            spec.name: adapt(spec) for spec in admitted
            if defer and spec.name not in hot
        })
        tools = [adapt(spec) for spec in resident]
        if shelf:
            tools.append(adapt(loader))
        for name in sorted(allowed_mcp):
            group = self._mcp_tools.get(name)
            if group is not None:
                tools.extend(aggregate_budgeted_tools(group, self._mcp_act_envelope))
        return ToolSurface(
            scope=scope,
            tools=tools,
            resident=(spec.name for spec in resident),
            shelf=shelf,
            admitted=(spec.name for spec in admitted),
            render=lambda names, hot: self._digest_lines(names, hot=hot),
            # A shelved tool called by name loads on the spot: without it, every direct call
            # costs a failed round trip and a cache miss.
            hooks=(ShelfLoader(shelf),) if shelf else (),
        )
