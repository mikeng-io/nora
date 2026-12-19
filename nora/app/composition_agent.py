from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from nora.agent.dreamer import TOOL_RESULT_CAPS
from nora.agent.mcp import McpMount, build_mcp_tools
from nora.agent.registry import ToolRegistry
from nora.agent.subagent_desk import SubagentDesk
from nora.app.composition_helpers import _note_unit_of, _reasoning_effort
from nora.app.composition_media import _describe_max_bytes, _describe_models, _describe_providers
from nora.app.composition_readers import external_files_source, google_credentials
from nora.app.subagent_backend import SubagentBackend
from nora.app.subagent_wiring import build_subagent_backend
from nora.domain.ports import ComputeBackend
from nora.domain.subagent import SUBAGENT_KIND
from nora.infra.parking import ParkingClient, StreetParkingClient
from nora.infra.releases import GithubReleases
from nora.infra.sql.fetched_pages import SqlFetchedPageStore
from nora.infra.sql.social_stream import readable_social_store
from nora.infra.sql.video_readings import SqlVideoReadingStore
from nora.infra.transit.client import TransitClient
from nora.infra.version import VersionManifest

"""Agent surface wiring steps: registry, MCP, backends."""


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


def mcp(cfg: Any)-> McpWiring:

    # `nora.agent` may not import `nora.config` (import-linter's "only app and
    # __main__ read config") — this is the conversion point, the same shape
    # `ReminderCaps(**cfg.reminders.model_dump())` already uses just below.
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


def desk(cfg: Any, clock: Any, compute_jobs: Any, document_service: Any)-> DeskWiring:

    # The sub-agent desk the four `subagent_*` tools call: built ONLY under
    # `[subagent] enabled`, so off the registry withholds the tools. The worker is attached below,
    # once built, because its closed tool list is built from this registry.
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
    video_desk: Any, vision_client: Any, voice_presence: Any, weather_client: Any,
    social_actions: Any = None,
) -> RegistryWiring:
    return RegistryWiring(
        tool_registry=_build_tool_registry(
        room_management=room_management,
        allowlist=allowlist, blobs=blobs, browser=browser, browser_manager=browser_manager,
        cfg=cfg, clock=clock, computer=computer, computer_admission=computer_admission,
        computer_context=computer_context, computer_scope_for=computer_scope_for,
        computer_events=computer_events, computer_exports=computer_exports,
        computer_leases=computer_leases, computer_sessions=computer_sessions,
        computer_settings=computer_settings, content_checks=content_checks,
        profile_reader=profile_reader, discord_presence=discord_presence,
        document_service=document_service, engine=engine,
        fetch_client=fetch_client, geocoder=geocoder, giphy_client=giphy_client,
        image_generator=image_generator, image_refs_allowed=image_refs_allowed,
        lineage=lineage, mcp_tool_groups=mcp_tool_groups,
        media_descriptions=media_descriptions, media_join=media_join,
        media_objects=media_objects,
        graph_retrieval=graph_retrieval,
        engagement_graph_retrieval=engagement_graph_retrieval,
        intention_admission=intention_admission,
        metrics=metrics, mobility=mobility, music_bridge=music_bridge,
        observation_store=observation_store, persons=persons,
        presence_circles=presence_circles, presence_reader=presence_reader,
        presence_store=presence_store,
        reaction_picker=reaction_picker,
        refresher=refresher, relay=relay,
        route_client=route_client, search_client=search_client,
        social_client=social_client, social_actions=social_actions,
        steam_client=steam_client, subagent_desk=subagent_desk,
        version_manifest=version_manifest,
        video_desk=video_desk, vision_client=vision_client, voice_presence=voice_presence,
        weather_client=weather_client
        )
    )


def _build_tool_registry(
    browser_manager: Any, music_bridge: Any, presence_circles: Any,
    reaction_picker: Any, steam_client: Any, cfg: Any, route_client: Any,
    computer_admission: Any, computer_sessions: Any, video_desk: Any, fetch_client: Any,
    persons: Any, computer_leases: Any, media_descriptions: Any, media_join: Any,
    geocoder: Any, metrics: Any, media_objects: Any,
    computer_scope_for: Any, content_checks: Any, profile_reader: Any,
    subagent_desk: Any, giphy_client: Any, discord_presence: Any, computer: Any,
    presence_store: Any, mcp_tool_groups: Any, image_generator: Any,
    observation_store: Any,
    graph_retrieval: Any, engagement_graph_retrieval: Any, intention_admission: Any,
    browser: Any, computer_context: Any, computer_settings: Any, presence_reader: Any,
    search_client: Any, engine: Any, version_manifest: Any,
    allowlist: Any, voice_presence: Any, relay: Any, weather_client: Any,
    vision_client: Any, refresher: Any, image_refs_allowed: Any, clock: Any,
    document_service: Any, lineage: Any, blobs: Any,
    social_client: Any,
    computer_exports: Any, mobility: Any, computer_events: Any, room_management: Any = None,
    social_actions: Any = None,
) -> Any:
    """The native tool surface's collaborator registry."""
    import nora.memory as memory_area
    from nora.app.activity import DigitalActivity
    from nora.domain.activity import COALESCE_GAP_SECONDS, MIN_DURATION_SECONDS
    from nora.infra.sql.activity import SqlActivityStore
    from nora.platform.discord.discord_presence import DiscordActivity

    sources = []
    if steam_client is not None:
        sources.append(steam_client)
    if discord_presence is not None or voice_presence is not None:
        sources.append(DiscordActivity(discord_presence, voice_presence))
    if sources:
        presence_reader.activity = DigitalActivity(
            SqlActivityStore(
                engine, engine.get_execution_options()["item_registration"],
                min_duration_seconds=int(cfg.credentials.get(
                    "NORA_ACTIVITY_MIN_DURATION_SECONDS", MIN_DURATION_SECONDS)),
                coalesce_gap_seconds=int(cfg.credentials.get(
                    "NORA_ACTIVITY_COALESCE_GAP_SECONDS", COALESCE_GAP_SECONDS)),
            ),
            lineage._access, memory_area.wire.graph_query_engine(engine, lineage._access, lineage),
            tuple(sources),
        )
    return ToolRegistry(
        room_management=room_management,
        engagement_graph_retrieval=engagement_graph_retrieval,
        intention_admission=intention_admission,
        display_name=cfg.doctrine.display_name,
        # `[external_files]` (ships off): the source a shared file link is
        # opened through; None answers the open `unavailable`.
        external_files=external_files_source(
            cfg, google=google_credentials(cfg, metrics=metrics)
        ),
        google_account=cfg.google.account,
        subagent=subagent_desk,
        ai_peer=cfg.agent.name,
        mcp_tools=mcp_tool_groups,
        mcp_act_envelope=memory_area.wire.act_envelope(engine) if mcp_tool_groups else None,
        # The document tools: ships OFF, and off the
        # registry withholds all three from every turn.
        documents=document_service if cfg.documents.enabled else None,
        # Budget names are validated at configuration load.
        budget_overrides=cfg.llm.budgets,
        content_checks=content_checks,
        **_memory_tool_args(
            profile_reader=profile_reader,
            engine=engine, lineage=lineage,
            graph_retrieval=graph_retrieval,
            timezone=cfg.cognition.timezone,
        ),
        **_record_tool_args(
            cfg=cfg, engine=engine, observation_store=observation_store,
            persons=persons,
        ),
        **_media_tool_args(
            blobs=blobs, cfg=cfg, engine=engine, image_generator=image_generator,
            image_refs_allowed=image_refs_allowed,
            media_descriptions=media_descriptions, media_join=media_join,
            media_objects=media_objects, video_desk=video_desk,
        ),
        **_computer_tool_args(
            browser=browser, browser_manager=browser_manager, cfg=cfg,
            computer=computer, computer_admission=computer_admission,
            computer_context=computer_context,
            computer_scope_for=computer_scope_for,
            computer_events=computer_events, computer_exports=computer_exports,
            computer_leases=computer_leases, computer_sessions=computer_sessions,
            computer_settings=computer_settings,
        ),
        **_room_tool_args(
            geocoder=geocoder,
            mobility=mobility, presence_circles=presence_circles,
            presence_reader=presence_reader, presence_store=presence_store,
            weather_client=weather_client,
        ),
        clock=clock, unit_for=_note_unit_of(allowlist),
        **_lookup_tool_args(
            cfg=cfg, fetch_client=fetch_client, giphy_client=giphy_client,
            music_bridge=music_bridge, reaction_picker=reaction_picker,
            refresher=refresher, relay=relay, route_client=route_client,
            search_client=search_client, social_client=social_client,
            social_actions=social_actions,
            version_manifest=version_manifest, vision_client=vision_client,
        ),
    )


def _memory_tool_args(
    profile_reader: Any, engine: Any,
    lineage: Any,
    graph_retrieval: Any, *, timezone: str,
) -> Any:
    """Scoped graph tools and profiles."""
    import nora.memory as memory_area

    return {
        "graph_retrieval": graph_retrieval,
        # `graph_dispute`'s writes: the graph's dispute and forget verbs. No flag:
        # the engagement turn always reads the graph whose IDs the tool takes.
        "memory_intake": memory_area.wire.memory_intake(engine, timezone=timezone),
        "lineage": lineage,
        # Room profiles are read through the turn's graph scope.
        "profile_reader": profile_reader,
    }


def _record_tool_args(
    cfg: Any, engine: Any, observation_store: Any, persons: Any,
) -> Any:

    """The Record surface's tools: observations, social items and call log."""
    return {
        "observations": observation_store,
        # `social_read`: the social stream's recorded items, a SELECT, so no flag (an empty
        # Record answers `nothing_found`). Its store leaves out every item of a person whose
        # `identity.toml` block sets `social = false`, the same set the poller's store is given.
        "social_items": readable_social_store(engine, persons),
        # `web_fetch`'s own backend ([search] fetch_provider) and the page
        # index its offset/about reads answer from; the store is unconditional
        # like `tool_call_log_store` (one pool, one lifecycle).
        "fetched_pages": SqlFetchedPageStore(
            engine, horizon_days=cfg.memory.retention.horizon_days.get("fetched_pages"),
        ),
    }


def _media_tool_args(
    blobs: Any, cfg: Any, engine: Any, image_generator: Any,
    image_refs_allowed: Any, media_descriptions: Any, media_join: Any, media_objects: Any,
    video_desk: Any,
) -> Any:
    """The media tier's tools: describe geometry, blobs, readings, generators."""
    return {
        "video": video_desk,
        "video_ref_kinds": frozenset(
            kind
            for kind, allowed in (
                ("image", cfg.video_gen.allow_reference_images),
                ("video", cfg.video_gen.allow_reference_video),
                ("audio", cfg.video_gen.allow_reference_audio),
            )
            if allowed
        ),
        "describe_models": _describe_models(cfg),
        "describe_providers": _describe_providers(cfg),
        # `[media.describe.video]`'s chunk geometry: the SAME two numbers the comprehension pass
        # is built with just above, so `media_fetch`'s deliberate look reads a clip exactly as
        # far as the automatic read did.
        "video_chunk_seconds": cfg.media.describe.video.chunk_seconds,
        "video_max_chunks": cfg.media.describe.video.chunk_max,
        "media_join": media_join,
        "describe_max_bytes": _describe_max_bytes(cfg),
        "blobs": blobs,
        "descriptions": media_descriptions,
        "video_readings": SqlVideoReadingStore(engine),
        # The unified media index store — same engine, same lifecycle.
        "media_store": media_objects,
        "image_generator": image_generator,
        "image_refs_allowed": image_refs_allowed,
    }


def _computer_tool_args(
    browser: Any, browser_manager: Any, cfg: Any, computer: Any,
    computer_admission: Any, computer_context: Any, computer_scope_for: Any,
    computer_events: Any, computer_exports: Any, computer_leases: Any,
    computer_sessions: Any, computer_settings: Any,
) -> Any:
    """The computer tier's tools: runtime, queues, sessions, exports."""
    return {
        # Nora's computer: `computer` is `None` whenever `[computer] enabled`
        # is false; the audit store is always wired (see where it is built).
        "computer": computer,
        "computer_events": computer_events,
        "computer_settings": computer_settings,
        "computer_sessions": computer_sessions,
        "computer_leases": computer_leases,
        "computer_exports": computer_exports,
        "artifact_link_base": cfg.documents.public_url,
        "browser": browser,
        # The scoped computer ([computer.scoped]): the per-scope FIFO the
        # write-path tools queue through, and the task-owned tab manager
        # `computer_capture` calls. Both `None` in the shared-VM shape.
        "computer_admission": computer_admission,
        "browser_manager": browser_manager,
        # The canonical-DM resolver and the context cache's invalidation —
        # the SAME scope resolution the queue and the context block use, so
        # tools, block and worker jobs land on one VM.
        "computer_scope_for": computer_scope_for,
        "computer_context_invalidate": (
            computer_context.invalidate if computer_context is not None else None
        ),
    }


def _room_tool_args(
    geocoder: Any, mobility: Any, presence_circles: Any,
    presence_reader: Any, presence_store: Any,
    weather_client: Any,
) -> Any:
    """The room-aware tools: presence, where-been, weather, online state."""
    return {
        "weather": weather_client,
        "presence": presence_store,
        "circles": presence_circles,
        # Share derived location reads with the dashboard's mobility store.
        "mobility": mobility,
        # `room_list`/`transcript_read` read through the
        # SAME presence reader `<presence>` renders from: one model of which
        # rooms exist, not a second one for the tools.
        "rooms": presence_reader,
        "geocoder": geocoder,
    }


def _lookup_tool_args(
    cfg: Any, fetch_client: Any, giphy_client: Any, music_bridge: Any,
    reaction_picker: Any, refresher: Any, relay: Any, route_client: Any,
    search_client: Any, social_client: Any, version_manifest: Any, vision_client: Any,
    social_actions: Any = None,
) -> Any:
    """The outbound-lookup tools: search, fetch, route, vision, social, media lookups."""
    return {
        "transit": TransitClient(
            kmb_base_url=cfg.transit.kmb_base_url,
            mtr_schedule_url=cfg.transit.mtr_schedule_url,
            mtr_routes_url=cfg.transit.mtr_routes_url,
            mtr_stops_url=cfg.transit.mtr_stops_url,
        ),
        "parking": ParkingClient(index_url=cfg.tool_origins.parking_index_url),
        "street_parking": StreetParkingClient(
            spaces_url=cfg.street_parking.spaces_url,
            occupancy_url=cfg.street_parking.occupancy_url,
        ),
        "route": route_client,
        "vision": vision_client,
        "search": search_client,
        "fetch": fetch_client,
        "social": social_client,
        "social_actions": social_actions,
        # The same router, for the two LinkedIn tools, only when LinkedIn is
        # switched on. The config
        # refuses `[social.linkedin]` without `[social]`, so a router exists.
        "linkedin": social_client if cfg.social.linkedin.enabled else None,
        "relay": relay,
        "refresher": refresher,
        "versions": version_manifest,
        "releases": GithubReleases(base_url=cfg.tool_origins.releases_url),
        "giphy": giphy_client,
        "reaction": reaction_picker,
        "music": music_bridge,
    }


@dataclass(frozen=True)
class SubagentBackendWiring:
    subagent_backend: Any


def backend(
    audit: Any, cfg: Any, clock: Any, compute_backends: Any,
    compute_jobs: Any, computer_admission: Any, computer_scope_for: Any,
    metrics: Any, model_client_for: Any, persons: Any, registry: Any,
    rosters: Any, route_model: Any, subagent_desk: Any, subagents_context: Any,
    tier: Any, tool_registry: Any, access: Any = None,
    acts: Any = None, room_unit: Any = None,
) -> SubagentBackendWiring:
    # The sub-agent worker, registered under its kind for the poller below.
    # OFF by default: nothing is built and `compute_backends` stays empty. It needs the tool
    # registry (its closed tool list is built from it), which is why it sits here.
    subagent_backend: SubagentBackend | None = None
    if cfg.subagent.enabled:
        subagent_backend = build_subagent_backend(
            cfg=cfg,
            client=model_client_for("subagent"),
            tier=tier.model_copy(update={"model": route_model("subagent", tier.model)}),
            registry=tool_registry,
            store=audit,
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
            # The scoped computer's FIFO: when it is wired AND the job's room resolves a scope, the
            # job runs AS a `worker` segment — its own durable row the queue can grant, cancel and
            # drain, never a computer caller outside the FIFO it calls into.
            admission=computer_admission,
            scope_for=computer_scope_for,
            acts=acts, room_unit=room_unit,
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


def backends_check(cfg: Any, compute_backends: Any)-> BackendsCheckWiring:

    if cfg.compute.enabled and not compute_backends:
        log.warning(
            "[compute] enabled = true but no ComputeBackend is registered (the "
            "per-job container backend was retired, docs/design/computer/sandbox.md "
            "decision 4; `[subagent] enabled` registers the sub-agent worker, `[video_gen]` "
            "the video backend); the "
            "compute-job poller stays idle. Set enabled = false."
        )
    return BackendsCheckWiring()
