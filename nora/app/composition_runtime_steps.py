"""Runtime wiring phases for `nora.app.composition`: capabilities, agent, fire and loops."""

from __future__ import annotations

import importlib
from collections import ChainMap
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

import nora.computer as computer_area
import nora.conversation as conversation_area
import nora.location as location_area
import nora.memory as memory_area
import nora.music as music_area
import nora.people as people_area
import nora.voice as voice_area
from nora.app.composition_agent import (
    backend,
    backends,
    backends_check,
    build_registry,
    desk,
    mcp,
)
from nora.app.composition_bridge import runtime as bridge_runtime_wiring
from nora.app.composition_dreamer import enabled as dreamer_enabled
from nora.app.composition_fire import build_recover, compute_poller
from nora.app.composition_fire import path as fire_path_wiring
from nora.app.composition_live_call import build_live_passes
from nora.app.composition_loops import area_loops
from nora.app.composition_pipelines import (
    build_dispatcher,
    build_engagement,
    build_graph_admission,
    build_ingest,
)
from nora.app.composition_platforms import presence_preflight
from nora.app.composition_proactive import build_proactive
from nora.app.composition_recognition import before_sending, people_there
from nora.app.composition_runtime import build_slots
from nora.app.composition_social import expiry, poller, summons
from nora.app.composition_steps import (
    ContentVoiceWiring,
    CoreWiring,
    LateRefs,
    PlatformsModelsWiring,
)
from nora.app.composition_stores import build_otp
from nora.app.composition_wake import build_wake
from nora.app.draft_send import draft_sender
from nora.app.first_account_chat import first_accounts
from nora.app.graph_observe import graph_observe
from nora.app.lifecycle import StartupOwner
from nora.app.operator_door import operator_parts
from nora.app.proactive_fire import FireAgent, FireRoom
from nora.app.source_health import AdapterHealthRecorder
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import Config
from nora.domain.lineage import PORTAL
from nora.domain.ports import MusicBridges
from nora.engagement.graph_context import EngagementGraph
from nora.infra.embedder import LlamaEmbedder, fingerprint, model_file
from nora.infra.sql.dropped_history import DroppedHistory
from nora.infra.sql.memory_embed import MemoryEmbedWorker
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.infra.sql.work_nudges import nudges_of
from nora.obs.metrics import Metrics
from nora.platform.portal import PortalSurface
from nora.policy import Policy

from .runtime import ComputerLifecycle

_DepsT = TypeVar("_DepsT")


@dataclass(frozen=True)
class CapabilitiesWiring:
    comprehension: Any
    media_descriptions: Any
    vision_client: Any
    slots: Any
    first_holder: Any
    ingest: Any
    fetch_client: Any
    search_client: Any
    watch_client: Any
    social_client: Any
    social_subjects: Any
    social_actions: Any
    steam_client: Any
    presence_circles: Any
    presence_store: Any
    image_generator: Any
    image_refs_allowed: Any
    oauth_keepalive: Any
    preview_source: Any
    refresher: Any
    geocoder: Any
    compute_backends: Any
    video_desk: Any
    computer_settings: Any
    computer_exports: Any
    mcp_tool_groups: Any
    version_manifest: Any
    giphy_client: Any
    reaction_picker: Any
    sending: Any
    relay: Any
    discord_presence: Any
    music_bridge: MusicBridges
    voice_presence: Any
    subagent_desk: Any
    graph_assembler: Any
    graph_reads: Any
    revisions: Any
    graph_admission: Any
    engagement_graph: EngagementGraph


@dataclass(frozen=True)
class AgentSurfaceWiring:
    tool_registry: Any
    subagent_backend: Any
    engagement: Any


@dataclass(frozen=True)
class FireWiring:
    fire_path: Any
    proactive_poller: Any
    job_results: Any


@dataclass(frozen=True)
class LoopsServicesWiring:
    social_perception: Any
    social_poller: Any
    recognition_loop: Any
    story_expiry: Any
    live_passes: Any
    dispatcher: Any
    bridge_runtime: Any
    dreamer_runtime: Any
    wake_poller: Any
    otp: Any
    computer_sweeper: Any


def _compose_graph_context(
    *, cfg: Config, content_checks: bool, metrics: Metrics,
    graph_read_timeout_seconds: float | None, core: CoreWiring,
    content: ContentVoiceWiring, platforms: PlatformsModelsWiring, slots: Any,
    engagement_graph_cls: Callable[..., EngagementGraph] = EngagementGraph,
) -> tuple[Any, Any, Any, Any, EngagementGraph]:
    """Wire graph context assembly, admission, revisions and engagement graph reader."""
    graph_assembler, graph_reads = memory_area.wire.configured_graph_context(
        core.engine, core.access, platforms.lineage, zone=cfg.cognition.zone,
        embed=cfg.memory.index.embed, metrics=metrics,
        embedder_url=cfg.memory.index.embedder_url, embedder_model=cfg.memory.index.embedder_model,
        search_titles=cfg.memory.index.search_titles,
    )
    revisions = core.engine.get_execution_options()["item_registration"].revisions
    graph_admission = build_graph_admission(
        memory_area.wire, platforms.dreamer_instructions, cfg, core.engine, core.access,
        core.persons_view, core.allowlist, content.doctrine_store, content_checks, metrics,
        slots, platforms.model_client_for, skills=platforms.skills,
        who_is_there=people_there(core.access, platforms.rosters, platforms.registry),
    )
    engagement_graph = engagement_graph_cls(
        core.access, memory_area.wire.message_graph_ids(
            core.engine, core.access, platforms.lineage, zone=cfg.cognition.zone,
        ), graph_assembler,
        timeout_seconds=12 if graph_read_timeout_seconds is None else graph_read_timeout_seconds,
    )
    return graph_assembler, graph_reads, revisions, graph_admission, engagement_graph


async def compose_capabilities(
    *, cfg: Config, clock: Callable[[], datetime], content_checks: bool, metrics: Metrics,
    graph_read_timeout_seconds: float | None, core: CoreWiring, content: ContentVoiceWiring,
    platforms: PlatformsModelsWiring, refs: LateRefs,
    engagement_graph_cls: Callable[..., EngagementGraph] = EngagementGraph,
) -> CapabilitiesWiring:
    """Wire media describers, ingest, external/social/location clients, relay and graph context."""
    # Kept dynamic while `nora.media` and `nora.social` stay outside strict mypy's package target.
    media_wire = importlib.import_module("nora.media").wire
    social_wire = importlib.import_module("nora.social").wire
    describers = media_wire.describers(
        _spawn=platforms.spawn, blobs=platforms.blobs, cfg=cfg, content_checks=content_checks,
        engine=core.engine, extra_model_clients=platforms.extra_model_clients,
        media_objects=content.media_objects, metrics=metrics,
        model_client_for=platforms.model_client_for, route_model=platforms.route_model,
        tier=platforms.tier,
    )
    slots = build_slots(
        background=platforms.background, cfg=cfg, policy=core.allowlist, engine=core.engine,
    ).slots
    first = first_accounts(
        cfg, core.managed.services, core.engine, adapters=platforms.registry.adapters,
        records=core.record_store, doctrine_store=content.doctrine_store, metrics=metrics,
        slots=slots,
    )
    ingest = build_ingest(
        _spawn=platforms.spawn, access=core.access, allowlist=core.allowlist,
        record_store=core.record_store, blobs=platforms.blobs, cfg=cfg,
        comprehension=describers.comprehension, media_objects=content.media_objects,
        media_sources=platforms.media_sources, metrics=metrics, policy=platforms.policy,
        sticker_reader=describers.sticker_reader, transcriber=describers.transcriber,
        link_step=first.step,
    ).ingest
    m_search = media_wire.search(cfg=cfg)
    sc = social_wire.clients(
        allowlist=core.allowlist, cfg=cfg, persons=core.persons_view, metrics=metrics,
        clock=clock, zone=cfg.cognition.zone, access=core.access,
        act_envelope=memory_area.wire.act_envelope(core.engine),
        recorded_items=memory_area.wire.recorded_social_items(core.engine, clock, core.access),
    )
    steam_client = people_area.wire.steam(cfg=cfg).steam_client
    loc_presence = location_area.wire.presence(
        cfg=cfg, engine=core.engine, metrics=metrics, persons=core.persons_view,
        access=core.access,
    )
    m_images = media_wire.images(
        cfg=cfg, metrics=metrics, cloud_credentials=content.cloud_creds,
    )
    refresher = location_area.wire.refresh(
        cfg=cfg, presence_store=loc_presence.presence_store,
    ).refresher
    geocoder = location_area.wire.geocoder(cfg=cfg, engine=core.engine).geocoder
    compute_backends = backends().compute_backends
    video_desk = media_wire.video(
        cfg=cfg, clock=clock, compute_backends=compute_backends,
        compute_jobs=core.compute_jobs, metrics=metrics,
    ).video_desk
    comp_settings = computer_area.wire.settings(cfg=cfg).computer_settings
    comp_exports = computer_area.wire.exports(engine=core.engine).computer_exports
    agent_mcp = mcp(cfg=cfg)
    conv_reactions = conversation_area.wire.reactions(
        cfg=cfg, content_checks=content_checks, doctrine_store=content.doctrine_store,
        metrics=metrics,
    )
    sending = before_sending(
        core.access, platforms.rosters, platforms.registry, platforms.lineage)
    relay = (await conversation_area.wire.relay(
        access=core.access, allowlist=core.allowlist, cfg=cfg, content_checks=content_checks,
        engine=core.engine, fire_path=lambda: refs.fire_path, metrics=metrics,
        presence_reader=platforms.presence_reader, slots=slots, sending=sending,
    )).relay
    v_platforms = voice_area.wire.platforms(
        _discord_bridge=core.discord_bridge, cfg=cfg, discord_control=core.discord_control,
        music_manager=content.music_manager, registry=platforms.registry,
        resolve_music_channel=content.resolve_music_channel,
        voice_guild_ids=content.voice_guild_ids, voice_hub=content.voice_hub,
    )
    music_bridge = MusicBridges(
        voice=v_platforms.music_bridge,
        group=music_area.wire.chat(
            core.engine, member_units=core.access.member_units,
            canonical_person=core.access.canonical_person,
            effects=memory_area.EffectRecorder(memory_area.wire.act_envelope(core.engine)),
        ) if cfg.api.public.enabled else None,
    )
    subagent_desk = desk(
        cfg=cfg, clock=clock, compute_jobs=core.compute_jobs,
        document_service=content.document_service,
    ).subagent_desk
    graph_assembler, graph_reads, revisions, graph_admission, engagement_graph = (
        _compose_graph_context(
            cfg=cfg, content_checks=content_checks, metrics=metrics,
            graph_read_timeout_seconds=graph_read_timeout_seconds,
            core=core, content=content, platforms=platforms, slots=slots,
            engagement_graph_cls=engagement_graph_cls,
        )
    )
    return CapabilitiesWiring(
        comprehension=describers.comprehension, media_descriptions=describers.media_descriptions,
        vision_client=describers.vision_client, slots=slots, first_holder=first.holder,
        ingest=ingest, fetch_client=m_search.fetch_client, search_client=m_search.search_client,
        watch_client=m_search.watch_client, social_client=sc.social_client,
        social_subjects=sc.social_subjects, social_actions=sc.social_actions,
        steam_client=steam_client, presence_circles=loc_presence.presence_circles,
        presence_store=loc_presence.presence_store, image_generator=m_images.image_generator,
        image_refs_allowed=m_images.image_refs_allowed, oauth_keepalive=m_images.oauth_keepalive,
        preview_source=m_images.preview_source, refresher=refresher, geocoder=geocoder,
        compute_backends=compute_backends, video_desk=video_desk, computer_settings=comp_settings,
        computer_exports=comp_exports, mcp_tool_groups=agent_mcp.mcp_tool_groups,
        version_manifest=agent_mcp.version_manifest, giphy_client=conv_reactions.giphy_client,
        reaction_picker=conv_reactions.reaction_picker, sending=sending, relay=relay,
        discord_presence=v_platforms.discord_presence, music_bridge=music_bridge,
        voice_presence=v_platforms.voice_presence, subagent_desk=subagent_desk,
        graph_assembler=graph_assembler, graph_reads=graph_reads, revisions=revisions,
        graph_admission=graph_admission, engagement_graph=engagement_graph,
    )


def compose_agent_surface(
    *, cfg: Config, clock: Callable[[], datetime], content_checks: bool, metrics: Metrics,
    owner: StartupOwner, core: CoreWiring, content: ContentVoiceWiring,
    platforms: PlatformsModelsWiring, capabilities: CapabilitiesWiring,
) -> AgentSurfaceWiring:
    """Wire tool registry, subagent worker, computer dispatch, preflight and engagement."""
    comp = core.computer
    tool_registry = build_registry(
        allowlist=core.allowlist, blobs=platforms.blobs, browser=platforms.browser,
        browser_manager=comp.browser_manager, cfg=cfg, clock=clock, computer=comp.computer,
        computer_admission=comp.computer_admission, computer_context=comp.computer_context,
        computer_scope_for=comp.computer_scope_for, computer_events=comp.computer_events,
        computer_exports=capabilities.computer_exports, computer_leases=comp.computer_leases,
        computer_sessions=comp.computer_sessions, computer_settings=capabilities.computer_settings,
        content_checks=content_checks, discord_presence=capabilities.discord_presence,
        profile_reader=capabilities.graph_assembler, document_service=content.document_service,
        engine=core.engine, fetch_client=capabilities.fetch_client, geocoder=capabilities.geocoder,
        giphy_client=capabilities.giphy_client, image_generator=capabilities.image_generator,
        image_refs_allowed=capabilities.image_refs_allowed, lineage=platforms.lineage,
        mcp_tool_groups=capabilities.mcp_tool_groups,
        media_descriptions=capabilities.media_descriptions, media_join=content.media_join,
        media_objects=content.media_objects, graph_retrieval=capabilities.graph_reads,
        engagement_graph_retrieval=capabilities.graph_reads,
        intention_admission=capabilities.graph_admission, metrics=metrics, mobility=core.mobility,
        music_bridge=capabilities.music_bridge, observation_store=core.observation_store,
        persons=core.persons_view, presence_circles=capabilities.presence_circles,
        presence_reader=platforms.presence_reader, presence_store=capabilities.presence_store,
        reaction_picker=capabilities.reaction_picker, refresher=capabilities.refresher,
        relay=capabilities.relay, route_client=content.route_client,
        room_management=platforms.room_commands, search_client=capabilities.search_client,
        social_client=capabilities.social_client, social_actions=capabilities.social_actions,
        steam_client=capabilities.steam_client, managed=core.managed.services,
        subagent_desk=capabilities.subagent_desk, version_manifest=capabilities.version_manifest,
        video_desk=capabilities.video_desk, vision_client=capabilities.vision_client,
        voice_presence=capabilities.voice_presence,
    ).tool_registry
    subagent_backend = backend(
        access=core.access, acts=memory_area.wire.act_envelope(core.engine),
        room_unit=core.engine.get_execution_options()["item_registration"].scope.room_unit,
        record_store=core.record_store, nudges=nudges_of(core.engine), cfg=cfg, clock=clock,
        compute_backends=capabilities.compute_backends, compute_jobs=core.compute_jobs,
        computer_admission=comp.computer_admission, computer_scope_for=comp.computer_scope_for,
        metrics=metrics, model_client_for=platforms.model_client_for, persons=core.persons_view,
        registry=platforms.registry, rosters=platforms.rosters, route_model=platforms.route_model,
        subagent_desk=capabilities.subagent_desk, subagents_context=content.subagents_context,
        tier=platforms.tier, tool_registry=tool_registry,
    ).subagent_backend
    owner.own_subagent(subagent_backend)
    computer_area.wire.dispatch(
        access=core.access, allowlist=core.allowlist, record_store=core.record_store,
        compute_backends=capabilities.compute_backends,
        computer_queue_runner=comp.computer_queue_runner,
        computer_scope_for=comp.computer_scope_for,
        computer_task_backend=comp.computer_task_backend, metrics=metrics,
        persons=core.persons_view, registry=platforms.registry, rosters=platforms.rosters,
        tool_registry=tool_registry,
    )
    backends_check(cfg=cfg, compute_backends=capabilities.compute_backends)
    presence_preflight(
        allowlist=core.allowlist, background=platforms.background, content_checks=content_checks,
        persons=core.persons_view, presence_store=capabilities.presence_store,
        registry=platforms.registry, rosters=platforms.rosters, access=core.access,
    )
    engagement = build_engagement(
        access=core.access, allowlist=core.allowlist, assembler=platforms.assembler,
        record_store=core.record_store, background=platforms.background, cfg=cfg, clock=clock,
        debounce=platforms.debounce, graph=capabilities.engagement_graph,
        decision_log=content.decision_log, doctrine_store=content.doctrine_store,
        limits=platforms.limits, llm_state=platforms.llm_state, metrics=metrics,
        persons=core.persons_view, preview_source=capabilities.preview_source,
        reasoning_strip_store=core.reasoning_strip_store, registry=platforms.registry,
        room_commands=platforms.room_commands, rosters=platforms.rosters, runner=platforms.runner,
        slots=capabilities.slots, tag_trace_store=core.tag_trace_store, tier=platforms.tier,
        tool_call_log_store=core.tool_call_log_store, tool_registry=tool_registry,
        engine=core.engine, sending=capabilities.sending, look_runner=platforms.look_runner,
    ).engagement
    return AgentSurfaceWiring(
        tool_registry=tool_registry, subagent_backend=subagent_backend, engagement=engagement,
    )


async def compose_fire_and_proactive(
    *, cfg: Config, clock: Callable[[], datetime], metrics: Metrics, core: CoreWiring,
    content: ContentVoiceWiring, platforms: PlatformsModelsWiring,
    capabilities: CapabilitiesWiring, agent: AgentSurfaceWiring, refs: LateRefs,
) -> FireWiring:
    """Recover stranded compute jobs and wire fire delivery, proactive poller and job poller."""
    media_wire = importlib.import_module("nora.media").wire
    surface: Any = PortalSurface(
        hold_files=media_wire.portal_custody(core.engine, blobs=platforms.blobs))
    lost_jobs = (await build_recover(
        clock=clock, compute_backends=capabilities.compute_backends,
        compute_jobs=core.compute_jobs, metrics=metrics,
    )).lost_jobs
    fire_path = fire_path_wiring(
        access=core.access, graph=capabilities.engagement_graph, allowlist=core.allowlist,
        record_store=core.record_store, background=platforms.background, cfg=cfg, clock=clock,
        decision_log=content.decision_log, doctrine_store=content.doctrine_store,
        limits=platforms.limits, lineage=platforms.lineage, llm_state=platforms.llm_state,
        lost_jobs=lost_jobs, media_join=content.media_join, metrics=metrics,
        persons=core.persons_view, presence_reader=platforms.presence_reader,
        preview_source=capabilities.preview_source, proactive_runner=platforms.proactive_runner,
        quote_window=content.quote_window, reasoning_strip_store=core.reasoning_strip_store,
        registry=platforms.registry, rosters=platforms.rosters, runner=platforms.runner,
        shared=platforms.action_state, slots=capabilities.slots,
        tag_trace_store=core.tag_trace_store, tool_call_log_store=core.tool_call_log_store,
        tool_registry=agent.tool_registry, sending=capabilities.sending,
    ).fire_path
    refs.fire_path = fire_path
    proactive_poller = build_proactive(
        memory_area.wire, core.engine, cfg.heartbeat, clock, capabilities.slots,
        FireRoom(
            core.access, core.record_store, core.persons_view, content.quote_window,
            platforms.presence_reader, core.allowlist,
            # Over the live adapters, so one that is registered later is found.
            ChainMap({PORTAL: surface}, platforms.registry.adapters),
            platforms.rosters, capabilities.preview_source, content.documents_context,
            SqlTranscriptHistory(core.engine), content.media_join,
        ),
        FireAgent(
            platforms.proactive_runner, agent.tool_registry, content.doctrine_store,
            cfg.doctrine.canary, cfg.doctrine.display_name, cfg.store.context_window,
            platforms.limits, cfg.llm.defer_tools, cfg.heartbeat.timeout_seconds, metrics,
            capabilities.revisions, core.tool_call_log_store, core.reasoning_strip_store,
        ),
        capabilities.graph_assembler, capabilities.sending,
        zone=cfg.cognition.zone,
    )
    job_results = compute_poller(
        allowlist=core.allowlist, background=platforms.background, blobs=platforms.blobs,
        cfg=cfg, clock=clock, compute_backends=capabilities.compute_backends,
        compute_jobs=core.compute_jobs, document_service=content.document_service,
        fire_path=fire_path, media_objects=content.media_objects, metrics=metrics,
        slots=capabilities.slots, access=core.access, persons=core.persons_view,
        nudges=nudges_of(core.engine), sending=capabilities.sending,
    )
    return FireWiring(
        fire_path=fire_path, proactive_poller=proactive_poller, job_results=job_results,
    )


async def compose_loops_and_services(
    *, cfg: Config, clock: Callable[[], datetime], content_checks: bool, is_wall_clock: bool,
    metrics: Metrics, owner: StartupOwner, loops: bool, core: CoreWiring,
    content: ContentVoiceWiring, platforms: PlatformsModelsWiring,
    capabilities: CapabilitiesWiring, agent: AgentSurfaceWiring,
    build_otp_fn: Callable[..., Any] = build_otp,
) -> LoopsServicesWiring:
    """Wire social loops, live calls, dispatcher, bridge runtime, dreamer, wake, OTP and sweeper."""
    media_wire = importlib.import_module("nora.media").wire
    summons(
        background=platforms.background, cfg=cfg, clock=clock, content_checks=content_checks,
        doctrine_store=content.doctrine_store, engine=core.engine, limits=platforms.limits,
        metrics=metrics, persons=core.persons_view, registry=platforms.registry,
        social_subjects=capabilities.social_subjects, summons_inbox=content.summons_inbox,
        summons_runner=platforms.summons_runner, summons_wired=content.summons_wired,
        tier=platforms.tier, tool_registry=agent.tool_registry,
    )
    s_poller = poller(
        allowlist=core.allowlist, blobs=platforms.blobs, cfg=cfg,
        comprehension=capabilities.comprehension, engine=core.engine,
        media_objects=content.media_objects, metrics=metrics, access=core.access,
        admission=capabilities.graph_admission, persons=core.persons_view,
        social_subjects=capabilities.social_subjects,
    )
    story_expiry = expiry(
        blobs=platforms.blobs, cfg=cfg, engine=core.engine, metrics=metrics,
    ).story_expiry
    live_passes = build_live_passes(
        cfg, engine=core.engine, access=core.access, policy=core.allowlist,
        assembler=platforms.assembler, records=core.record_store,
        graph=capabilities.engagement_graph, registry=agent.tool_registry,
        doctrine=content.doctrine_store, metrics=metrics,
    )
    dispatcher = build_dispatcher(
        background=platforms.background, engagement=agent.engagement, ingest=capabilities.ingest,
        room_command=platforms.room_commands.is_command,
    ).dispatcher
    bridge_runtime = (await bridge_runtime_wiring(
        access=core.access, allowlist=core.allowlist, cfg=cfg, engagement=agent.engagement,
        engine=core.engine, ingest=capabilities.ingest, metrics=metrics,
        observation_store=core.observation_store, onboarding=platforms.onboarding_runner,
        persons=core.persons_view, loops=loops, registry=platforms.registry,
        slots=capabilities.slots, owner=owner, record_store=core.record_store,
        hold_files=media_wire.portal_custody(core.engine, blobs=platforms.blobs),
        room_command=platforms.room_commands.is_command,
    )).bridge_runtime
    dreamer = dreamer_enabled(
        allowlist=core.allowlist, record_store=core.record_store, cfg=cfg,
        dreamer_instructions=platforms.dreamer_instructions, metrics=metrics,
        model_client_for=platforms.model_client_for,
        # The dream surface gets the selected backend's view, never a stale file answer.
        persons=core.persons_view, reasoning_strip_store=core.reasoning_strip_store,
        registry=platforms.registry, rosters=platforms.rosters, route_model=platforms.route_model,
        tier=platforms.tier, tool_registry=agent.tool_registry, access=core.access,
    )
    wake_poller = build_wake(
        cfg, dreamer.dreamer_runtime, platforms.dreamer_instructions, core.engine, core.access,
        platforms.lineage, core.allowlist, capabilities.graph_admission,
        capabilities.graph_assembler, core.record_store, platforms.presence_reader,
        content.documents_context, content.document_service, content.cognition_context_screen,
        capabilities.graph_reads, metrics, clock, platforms.rosters, platforms.registry,
        content_checks, content.media_join, review=dreamer.review, reviser=dreamer.reviser,
        lookup_source=dreamer.dream_tools, replaying=not is_wall_clock,
        positions=capabilities.presence_store,
    )
    otp = build_otp_fn(
        record_store=core.record_store, cfg=cfg, doctrine_store=content.doctrine_store,
        engine=core.engine, metrics=metrics, persons=core.persons_view,
        registry=platforms.registry, identity_services=core.managed.services,
    )
    comp = core.computer
    computer_sweeper = computer_area.wire.sweeper(
        cfg=cfg, computer=comp.computer, computer_events=comp.computer_events,
        computer_leases=comp.computer_leases, computer_sessions=comp.computer_sessions,
        metrics=metrics,
    ).computer_sweeper
    return LoopsServicesWiring(
        social_perception=s_poller.social_perception, social_poller=s_poller.social_poller,
        recognition_loop=s_poller.recognition_loop, story_expiry=story_expiry,
        live_passes=live_passes, dispatcher=dispatcher, bridge_runtime=bridge_runtime,
        dreamer_runtime=dreamer.dreamer_runtime, wake_poller=wake_poller, otp=otp,
        computer_sweeper=computer_sweeper,
    )


def assemble_dependencies(
    deps_cls: Callable[..., _DepsT], *, cfg: Config, clock: Callable[[], datetime],
    op_clock: Callable[[], datetime], content_checks: bool, metrics: Metrics,
    core: CoreWiring, content: ContentVoiceWiring, platforms: PlatformsModelsWiring,
    capabilities: CapabilitiesWiring, agent: AgentSurfaceWiring, fire: FireWiring,
    runtime_loops: LoopsServicesWiring,
) -> _DepsT:
    """Package all wired phase outputs into the immutable `Dependencies` graph."""
    media_wire = importlib.import_module("nora.media").wire
    comp = core.computer
    return deps_cls(
        config_reload=core.reload_files, discord_control=core.discord_control,
        record_store=core.record_store, persons=core.persons_view, access=core.access,
        managed_services=core.managed.services, managed_session=core.managed.session,
        metrics=metrics, media_join=content.media_join, policy=platforms.policy,
        assembler=platforms.assembler, ingest=capabilities.ingest, engagement=agent.engagement,
        woken_utterances=voice_area.wire.woken(
            cfg, runtime_loops.bridge_runtime.store, runtime_loops.dispatcher.on_message,
            _voice_room_of(core.allowlist),
        ),
        documents=content.documents_store, document_service=content.document_service,
        blobs=platforms.blobs, dispatcher=runtime_loops.dispatcher, adapter=platforms.adapter,
        registry=platforms.registry, bridge_runtime=runtime_loops.bridge_runtime,
        onboarding=platforms.onboarding_runner, fire_path=fire.fire_path,
        proactive_poller=fire.proactive_poller, self_presence=platforms.presence_reader,
        clock=clock, account=platforms.account, doctrine=content.doctrine,
        doctrine_store=content.doctrine_store, debounce=platforms.debounce,
        background=platforms.background, llm_state=platforms.llm_state,
        model_answers=platforms.model_answers, client=platforms.client,
        model_clients=platforms.extra_model_clients,
        dreamer_instructions=platforms.dreamer_instructions,
        dreamer_runtime=runtime_loops.dreamer_runtime, revisions=SqlRevisionStore(core.engine),
        speaker=content.speaker, voice_hub=content.voice_hub, voice_events=content.voice_events,
        wake_poller=runtime_loops.wake_poller, subagent_backend=agent.subagent_backend,
        computer_sweeper=runtime_loops.computer_sweeper,
        computer_sweep_seconds=cfg.computer.sessions.sweep_interval_seconds,
        computer_queue_runner=comp.computer_queue_runner, browser_manager=comp.browser_manager,
        browser_sweep_seconds=cfg.computer.scoped.browser_sweep_seconds,
        computer_lifecycle=(
            ComputerLifecycle(
                runner=comp.computer_queue_runner, manager=comp.browser_manager,
                sessions=runtime_loops.computer_sweeper,
                session_seconds=cfg.computer.sessions.sweep_interval_seconds, metrics=metrics,
                sweep_seconds=cfg.computer.scoped.browser_sweep_seconds,
            )
            if comp.computer_queue_runner is not None
            else None
        ),
        computer_probe=comp.computer_probe, computer=comp.computer,
        health_recorder=AdapterHealthRecorder(
            log=SqlSourceHealthLog(core.engine), clock=lambda: clock().timestamp(),
            metrics=metrics, timeout_seconds=cfg.cognition.store_timeout_seconds,
        ),
        otp=runtime_loops.otp, link_holder=capabilities.first_holder, slots=capabilities.slots,
        job_results=fire.job_results, live_passes=runtime_loops.live_passes,
        operator=operator_parts(
            cfg, core.engine, policy=core.allowlist, access=core.access,
            services=core.managed.services),
        custody=core.custody, owed_readings=capabilities.comprehension,
        drafts=draft_sender(
            cfg, relay=capabilities.relay, access=core.access, registry=platforms.registry,
            records=core.record_store, doctrine_store=content.doctrine_store, metrics=metrics,
            content_checks=content_checks,
        ),
        oauth_keepalive=capabilities.oauth_keepalive, social_poller=runtime_loops.social_poller,
        story_expiry=runtime_loops.story_expiry, social_perception=runtime_loops.social_perception,
        recognition_loop=runtime_loops.recognition_loop, usage=core.usage,
        audit_log=core.audit_log,
        area_loops=area_loops(
            cfg, core.engine, core.access, core.allowlist, core.managed, metrics,
            platforms.blobs, platforms.rosters, platforms.registry, core.custody,
        ),
        lapsed_files=media_wire.lapsed_files(core.engine, blobs=platforms.blobs),
        dropped_history=DroppedHistory(core.engine),
        graph_observe=graph_observe(
            core.engine, clock, metrics, capabilities.watch_client, operational_clock=op_clock,
            analytics=cfg.analytics,
            graph_reads=(core.access, platforms.lineage, cfg.cognition.zone),
            room_slots=WakeRoomSlots(core.allowlist, capabilities.slots),
            delivery_rooms=capabilities.graph_admission.rooms,
        ),
        memory_embed=(
            MemoryEmbedWorker(
                core.engine, LlamaEmbedder(cfg.memory.index.embedder_url),
                model=fingerprint(cfg.memory.index.embedder_model),
                model_file=model_file(cfg.memory.index.embedder_model),
                batch=cfg.memory.index.embed_batch, metrics=metrics, units=core.allowlist.units,
                blobs=platforms.blobs, media_inputs=memory_area.wire.read_media_inputs,
            )
            if cfg.memory.index.embed
            else None
        ),
    )


def _voice_room_of(policy: Policy) -> Callable[[str], str | None]:
    """Return None without a voice room because guessing would create rooms per channel."""

    def _resolve(guild_id: str) -> str | None:
        convo = policy.voice_room("discord", guild_id)
        return convo.primary_id if convo is not None else None

    return _resolve
