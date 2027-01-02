"""Agent surface wiring steps: registry, MCP, backends."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import nora.location as location_area
import nora.memory as memory_area
from nora.agent.dreamer import TOOL_RESULT_CAPS
from nora.agent.mcp import McpMount, build_mcp_tools
from nora.agent.registry import ToolRegistry
from nora.agent.subagent_desk import SubagentDesk
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
)
from nora.app.composition_asked_about import map_reads
from nora.app.composition_helpers import _note_unit_of, _reasoning_effort
from nora.app.composition_media import _describe_max_bytes, _describe_models, _describe_providers
from nora.app.composition_readers import external_files_source, google_credentials
from nora.app.composition_recognition import recognition_off
from nora.app.subagent_backend import SubagentBackend
from nora.app.subagent_wiring import build_subagent_backend
from nora.domain.ports import ComputeBackend
from nora.domain.subagent import SUBAGENT_KIND
from nora.domain.time_text import HER_ZONE
from nora.infra.releases import GithubReleases
from nora.infra.sql.fetched_pages import SqlFetchedPageStore
from nora.infra.sql.social_choice_store import social_store
from nora.infra.sql.video_readings import SqlVideoReadingStore
from nora.infra.version import VersionManifest

log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class BackendsWiring:
    compute_backends: Any


def backends() -> BackendsWiring:
    # Route pending jobs by kind and omit polling when no backend is registered.
    compute_backends: dict[str, ComputeBackend] = {}
    return BackendsWiring(compute_backends=compute_backends)


@dataclass(frozen=True)
class McpWiring:
    mcp_tool_groups: Any
    version_manifest: Any


def mcp(cfg: Any) -> McpWiring:
    # `nora.agent` may not import `nora.config`, so convert config mounts to agent types here.
    mcp_mounts = {
        name: McpMount(
            name=name,
            base_url=mount.base_url,
            token_env=mount.token_env,
            budget=mount.budget,
        )
        for name, mount in cfg.tools.mcp.items()
        if mount.enabled
    }
    mcp_tool_groups = build_mcp_tools(mcp_mounts, credentials=cfg.credentials)
    # Running identity and release history share the immutable build snapshot.
    version_manifest = VersionManifest()
    return McpWiring(mcp_tool_groups=mcp_tool_groups, version_manifest=version_manifest)


@dataclass(frozen=True)
class DeskWiring:
    subagent_desk: Any


def desk(cfg: Any, clock: Any, compute_jobs: Any, document_service: Any) -> DeskWiring:
    # Built only under `[subagent] enabled`, so when off the registry withholds the four tools.
    subagent_desk = (
        SubagentDesk(
            jobs=compute_jobs,
            clock=clock,
            documents=document_service if cfg.documents.enabled else None,
        )
        if cfg.subagent.enabled
        else None
    )
    return DeskWiring(subagent_desk=subagent_desk)


@dataclass(frozen=True)
class RegistryWiring:
    tool_registry: Any


def _attach_digital_activity(
    *, cfg: Any, engine: Any, lineage: Any, presence_reader: Any,
    steam_client: Any, discord_presence: Any, voice_presence: Any,
) -> None:
    """Wire live digital-activity sources onto the shared presence reader."""
    from nora.app.activity import DigitalActivity
    from nora.domain.activity import COALESCE_GAP_SECONDS, MIN_DURATION_SECONDS
    from nora.infra.sql.activity import SqlActivityStore
    from nora.platform.discord.discord_presence import DiscordActivity

    sources: list[Any] = []
    if steam_client is not None:
        sources.append(steam_client)
    if discord_presence is not None or voice_presence is not None:
        sources.append(DiscordActivity(discord_presence, voice_presence))
    if not sources:
        return
    presence_reader.activity = DigitalActivity(
        SqlActivityStore(
            engine,
            engine.get_execution_options()["item_registration"],
            min_duration_seconds=int(
                cfg.credentials.get("NORA_ACTIVITY_MIN_DURATION_SECONDS", MIN_DURATION_SECONDS)
            ),
            coalesce_gap_seconds=int(
                cfg.credentials.get("NORA_ACTIVITY_COALESCE_GAP_SECONDS", COALESCE_GAP_SECONDS)
            ),
        ),
        lineage._access,
        memory_area.wire.graph_query_engine(
            engine, lineage._access, lineage, zone=HER_ZONE),
        tuple(sources),
    )


def build_registry(
    allowlist: Any, blobs: Any, browser: Any, browser_manager: Any,
    cfg: Any, clock: Any, computer: Any, computer_admission: Any,
    computer_context: Any, computer_scope_for: Any, computer_events: Any,
    computer_exports: Any, computer_leases: Any, computer_sessions: Any,
    computer_settings: Any, content_checks: Any, profile_reader: Any, discord_presence: Any,
    document_service: Any, engine: Any, fetch_client: Any,
    geocoder: Any, giphy_client: Any, image_generator: Any, image_refs_allowed: Any,
    lineage: Any, mcp_tool_groups: Any, media_descriptions: Any,
    media_join: Any, media_objects: Any,
    metrics: Any, mobility: Any, music_bridge: Any,
    observation_store: Any, persons: Any, presence_circles: Any, presence_reader: Any,
    presence_store: Any, reaction_picker: Any,
    refresher: Any, relay: Any,
    route_client: Any, room_management: Any, search_client: Any, social_client: Any,
    graph_retrieval: Any,
    engagement_graph_retrieval: Any, intention_admission: Any,
    steam_client: Any, subagent_desk: Any, version_manifest: Any,
    video_desk: Any, vision_client: Any, voice_presence: Any,
    social_actions: Any = None, managed: Any = None,
) -> RegistryWiring:
    """Build the native tool surface's collaborator registry from per-area bundles."""
    from nora.app.plugins import plugin_tools

    _attach_digital_activity(
        cfg=cfg, engine=engine, lineage=lineage, presence_reader=presence_reader,
        steam_client=steam_client, discord_presence=discord_presence,
        voice_presence=voice_presence,
    )
    collaborators = ToolCollaborators(
        media=_media_tool_deps(
            blobs=blobs, cfg=cfg, engine=engine, image_generator=image_generator,
            image_refs_allowed=image_refs_allowed, media_join=media_join,
            media_objects=media_objects, metrics=metrics, video_desk=video_desk,
            vision_client=vision_client,
        ),
        computer=_computer_tool_deps(
            browser=browser, browser_manager=browser_manager, cfg=cfg,
            computer=computer, computer_admission=computer_admission,
            computer_context=computer_context, computer_scope_for=computer_scope_for,
            computer_events=computer_events, computer_exports=computer_exports,
            computer_leases=computer_leases, computer_sessions=computer_sessions,
            computer_settings=computer_settings,
        ),
        location=_location_tool_deps(
            allowlist=allowlist, cfg=cfg, engine=engine, geocoder=geocoder,
            lineage=lineage, managed=managed, metrics=metrics, mobility=mobility,
            presence_circles=presence_circles, presence_store=presence_store,
            refresher=refresher, route_client=route_client,
        ),
        memory=_memory_tool_deps(
            cfg=cfg, engine=engine, lineage=lineage, profile_reader=profile_reader,
            graph_retrieval=graph_retrieval,
            engagement_graph_retrieval=engagement_graph_retrieval,
            intention_admission=intention_admission,
        ),
        social_web=_social_web_tool_deps(
            access=lineage._access, cfg=cfg, engine=engine, fetch_client=fetch_client,
            persons=persons, search_client=search_client, social_client=social_client,
            social_actions=social_actions,
        ),
        conversation=_conversation_tool_deps(
            cfg=cfg, document_service=document_service, giphy_client=giphy_client,
            music_bridge=music_bridge, observation_store=observation_store,
            presence_reader=presence_reader, reaction_picker=reaction_picker,
            relay=relay, room_management=room_management,
        ),
        runtime=_runtime_tool_deps(
            allowlist=allowlist, cfg=cfg, clock=clock, content_checks=content_checks,
            subagent_desk=subagent_desk, version_manifest=version_manifest,
        ),
    )
    return RegistryWiring(
        tool_registry=ToolRegistry(
            zone=HER_ZONE,
            collaborators=collaborators,
            plugins=plugin_tools(cfg),
            descriptions=media_descriptions,
            mcp_tools=mcp_tool_groups,
            mcp_act_envelope=memory_area.wire.act_envelope(engine) if mcp_tool_groups else None,
            # Budget names are validated at configuration load.
            budget_overrides=cfg.llm.budgets,
        )
    )


def _memory_tool_deps(
    *, cfg: Any, engine: Any, lineage: Any, profile_reader: Any,
    graph_retrieval: Any, engagement_graph_retrieval: Any, intention_admission: Any,
) -> MemoryDeps:
    """Scoped graph tools, profiles, dispute intake and face recognition cancel."""
    return MemoryDeps(
        graph_retrieval=graph_retrieval,
        engagement_graph_retrieval=engagement_graph_retrieval,
        intention_admission=intention_admission,
        # `graph_dispute`'s writes: the engagement turn always reads the graph whose IDs it takes.
        memory_intake=memory_area.wire.memory_intake(
            engine, zone=ZoneInfo(cfg.cognition.timezone)),
        lineage=lineage,
        # Room profiles are read through the turn's graph scope.
        profile_reader=profile_reader,
        recognition_off=recognition_off(cfg, engine, lineage._access),
    )


def _social_web_tool_deps(
    *, access: Any, cfg: Any, engine: Any, fetch_client: Any,
    persons: Any, search_client: Any, social_client: Any, social_actions: Any = None,
) -> SocialWebDeps:
    """Web search/fetch, page index, social stream items and social actions."""
    return SocialWebDeps(
        search_source=search_client,
        fetch_source=fetch_client,
        # `web_fetch`'s page index for offset/about reads shares the main pool and lifecycle.
        fetched_pages=SqlFetchedPageStore(
            engine, horizon_days=cfg.memory.retention.horizon_days.get("fetched_pages"),
        ),
        social_source=social_client,
        # `social_read` excludes opted-out people through the same filter the poller uses.
        social_items=social_store(
            engine, persons, None if access is None else access.live_social_off,
        ),
        social_actions=social_actions,
    )


def _media_tool_deps(
    *, blobs: Any, cfg: Any, engine: Any, image_generator: Any,
    image_refs_allowed: Any, media_join: Any, media_objects: Any,
    metrics: Any, video_desk: Any, vision_client: Any,
) -> MediaDeps:
    """The media tier's tools: describe geometry, blobs, readings, generators and files."""
    return MediaDeps(
        vision_source=vision_client,
        blob_store=blobs,
        video_readings=SqlVideoReadingStore(engine),
        describe_models=_describe_models(cfg),
        describe_providers=_describe_providers(cfg),
        describe_max_bytes=_describe_max_bytes(cfg),
        # Match comprehension's chunk geometry so deliberate reads cover the same clip window.
        video_chunk_seconds=cfg.media.describe.video.chunk_seconds,
        video_max_chunks=cfg.media.describe.video.chunk_max,
        media_join=media_join,
        image_generator=image_generator,
        image_refs_allowed=image_refs_allowed,
        # The unified media index store shares the main engine and lifecycle.
        media_store=media_objects,
        video=video_desk,
        video_ref_kinds=frozenset(
            kind
            for kind, allowed in (
                ("image", cfg.video_gen.allow_reference_images),
                ("video", cfg.video_gen.allow_reference_video),
                ("audio", cfg.video_gen.allow_reference_audio),
            )
            if allowed
        ),
        # `[external_files]` ships off; None answers file opens `unavailable`.
        external_files=external_files_source(
            cfg, google=google_credentials(cfg, metrics=metrics),
        ),
        google_account=cfg.google.account,
    )


def _computer_tool_deps(
    *, browser: Any, browser_manager: Any, cfg: Any, computer: Any,
    computer_admission: Any, computer_context: Any, computer_scope_for: Any,
    computer_events: Any, computer_exports: Any, computer_leases: Any,
    computer_sessions: Any, computer_settings: Any,
) -> ComputerDeps:
    """The computer tier's tools: runtime, queues, sessions, exports."""
    return ComputerDeps(
        # `computer` is None while `[computer] enabled` is false; its audit store is always wired.
        computer=computer,
        computer_events=computer_events,
        computer_settings=computer_settings,
        computer_sessions=computer_sessions,
        computer_leases=computer_leases,
        computer_exports=computer_exports,
        artifact_link_base=cfg.documents.public_url,
        browser=browser,
        # Per-scope FIFO and task-owned tab manager under `[computer.scoped]`; None in shared mode.
        computer_admission=computer_admission,
        browser_manager=browser_manager,
        # Share scope resolution and context cache invalidation with the queue and context block.
        computer_scope_for=computer_scope_for,
        computer_context_invalidate=(
            computer_context.invalidate if computer_context is not None else None
        ),
    )


def _location_tool_deps(
    *, allowlist: Any, cfg: Any, engine: Any, geocoder: Any, lineage: Any,
    managed: Any, metrics: Any, mobility: Any, presence_circles: Any,
    presence_store: Any, refresher: Any, route_client: Any,
) -> LocationDeps:
    """The location tools: routes, presence, mobility, saved places, map reads and geocoder."""
    return LocationDeps(
        route_source=route_client,
        presence_source=presence_store,
        presence_circles=presence_circles,
        # Share derived location reads with the dashboard's mobility store.
        mobility=mobility,
        unit_places=location_area.wire.unit_places(engine, tz_name=HER_ZONE.key),
        map_reads=map_reads(
            cfg=cfg, metrics=metrics, engine=engine, lineage=lineage,
            managed=managed, policy=allowlist,
        ),
        refresher=refresher,
        geocoder=geocoder,
    )


def _conversation_tool_deps(
    *, cfg: Any, document_service: Any, giphy_client: Any, music_bridge: Any,
    observation_store: Any, presence_reader: Any, reaction_picker: Any,
    relay: Any, room_management: Any,
) -> ConversationDeps:
    """Room directory, observations, relay, documents, cards, music, reactions and commands."""
    return ConversationDeps(
        relay=relay,
        # `room_list` and `transcript_read` share the same presence reader as `<presence>`.
        rooms=presence_reader,
        observations=observation_store,
        giphy_source=giphy_client,
        reaction_picker=reaction_picker,
        music=music_bridge,
        # Document and card tools stay withheld whenever their feature flag is off.
        documents=document_service if cfg.documents.enabled else None,
        cards=document_service if cfg.cards.enabled else None,
        room_management=room_management,
    )


def _releases_client(cfg: Any) -> GithubReleases:
    """Build the GitHub releases reader pinned to the configured origin."""
    return GithubReleases(base_url=cfg.tool_origins.releases_url)


def _runtime_tool_deps(
    *, allowlist: Any, cfg: Any, clock: Any, content_checks: Any,
    subagent_desk: Any, version_manifest: Any,
) -> RuntimeDeps:
    """Deployment identity, clock, unit mapping, subagents, versions and safety flags."""
    return RuntimeDeps(
        display_name=cfg.doctrine.display_name,
        ai_peer=cfg.agent.name,
        unit_for=_note_unit_of(allowlist),
        clock=clock,
        subagent=subagent_desk,
        versions=version_manifest,
        releases=_releases_client(cfg),
        content_checks=content_checks,
    )


@dataclass(frozen=True)
class SubagentBackendWiring:
    subagent_backend: Any


def backend(
    record_store: Any, cfg: Any, clock: Any, compute_backends: Any,
    compute_jobs: Any, computer_admission: Any, computer_scope_for: Any,
    metrics: Any, model_client_for: Any, persons: Any, registry: Any,
    rosters: Any, route_model: Any, subagent_desk: Any, subagents_context: Any,
    tier: Any, tool_registry: Any, access: Any = None,
    acts: Any = None, room_unit: Any = None, nudges: Any = None,
) -> SubagentBackendWiring:
    # Off by default: built after the tool registry because its closed tool list derives from it.
    subagent_backend: SubagentBackend | None = None
    if cfg.subagent.enabled:
        subagent_backend = build_subagent_backend(
            cfg=cfg,
            client=model_client_for("subagent"),
            tier=tier.model_copy(update={"model": route_model("subagent", tier.model)}),
            registry=tool_registry,
            store=record_store,
            persons=persons,
            metrics=metrics,
            rosters=rosters,
            self_ids=registry.self_aliases(),
            clock=clock,
            access=access,
            result_caps=TOOL_RESULT_CAPS,
            reasoning_effort=str(
                _reasoning_effort(
                    cfg.subagent.reasoning_effort,
                    source="[subagent] reasoning_effort",
                )
            ),
            jobs=compute_jobs,
            # When scoped computer FIFO is wired, the job runs as a `worker` segment on that queue.
            admission=computer_admission,
            scope_for=computer_scope_for,
            acts=acts, room_unit=room_unit, nudges=nudges,
        )
        compute_backends[SUBAGENT_KIND] = subagent_backend
        if subagent_desk is not None:
            subagent_desk.attach(subagent_backend)
        if subagents_context is not None:
            subagents_context.attach(subagent_backend)
    return SubagentBackendWiring(subagent_backend=subagent_backend)


@dataclass(frozen=True)
class BackendsCheckWiring:
    pass


def backends_check(cfg: Any, compute_backends: Any) -> BackendsCheckWiring:
    if cfg.compute.enabled and not compute_backends:
        log.warning(
            "[compute] enabled = true but no ComputeBackend is registered (the "
            "per-job container backend was retired, docs/design/computer/sandbox.md "
            "decision 4; `[subagent] enabled` registers the sub-agent worker, `[video_gen]` "
            "the video backend); the "
            "compute-job poller stays idle. Set enabled = false."
        )
    return BackendsCheckWiring()
