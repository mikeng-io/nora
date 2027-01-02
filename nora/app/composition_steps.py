"""Foundation wiring phases for `nora.app.composition`: stores, voice, platforms and models."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import nora.computer as computer_area
import nora.conversation as conversation_area
import nora.documents as documents_area
import nora.location as location_area
import nora.memory as memory_area
import nora.people as people_area
import nora.subagents as subagents_area
import nora.voice as voice_area
from nora.app.composition_computer import ComputerWiring, build_computer
from nora.app.composition_documents import service as documents_service_wiring
from nora.app.composition_models import build_runner, lane, runners, source
from nora.app.composition_onboarding import onboarding
from nora.app.composition_pipelines import build_shared
from nora.app.composition_platforms import (
    adapters,
    channels,
    policies,
    signal_link_consent,
    signal_link_delivery,
)
from nora.app.composition_recognition import (
    close_lines,
    people_there,
    room_picture_names,
    with_member_lists,
)
from nora.app.composition_runtime import tasks
from nora.app.composition_social import inbox
from nora.app.composition_stores import (
    build_decision_log,
    build_doctrine,
    build_record_store,
    identity,
    identity_backend,
    instructions,
    obs_stores,
    observation,
    runtime_stores,
)
from nora.app.lifecycle import StartupOwner
from nora.config import Config
from nora.config.reload import BootConfig, ReloadFiles
from nora.domain.computer_vms import ScopedEndpoint
from nora.domain.time_text import HER_ZONE
from nora.infra.google.cloud_auth import shared_google_cloud_credentials
from nora.infra.sql.revisions import SqlRevisionStore
from nora.obs.metrics import Metrics


@dataclass
class LateRefs:
    """Lazy forward references captured by early closures and populated as phases finish."""

    reload_files: Any = None
    registry: Any = None
    background: Any = None
    doctrine_store: Any = None
    computer_context: Any = None
    fire_path: Any = None


@dataclass(frozen=True)
class CoreWiring:
    discord_bridge: Any
    channel_directory: Any
    discord_box: Any
    discord_control: Any
    allowlist: Any
    reload_files: ReloadFiles
    engine: Any
    managed: Any
    access: Any
    persons_view: Any
    custody: Any
    record_store: Any
    mobility: Any
    compute_jobs: Any
    tool_call_log_store: Any
    usage: Any
    audit_log: Any
    computer: ComputerWiring
    reasoning_strip_store: Any
    tag_trace_store: Any
    observation_store: Any


@dataclass(frozen=True)
class ContentVoiceWiring:
    media_objects: Any
    documents_store: Any
    route_client: Any
    cognition_context_screen: Any
    document_readers: Any
    document_service: Any
    documents_context: Any
    subagents_context: Any
    media_join: Any
    quote_window: Any
    decision_log: Any
    discord_token: Any
    music_manager: Any
    voice_hub: Any
    doctrine: Any
    doctrine_store: Any
    cloud_creds: Any
    speaker: Any
    resolve_music_channel: Any
    voice_events: Any
    voice_guild_ids: Any
    summons_inbox: Any
    summons_wired: Any


@dataclass(frozen=True)
class PlatformsModelsWiring:
    account: Any
    adapter: Any
    registry: Any
    dreamer_instructions: Any
    background: Any
    debounce: Any
    llm_state: Any
    model_answers: Any
    policy: Any
    presence_reader: Any
    rosters: Any
    room_commands: Any
    onboarding_runner: Any
    unit_rooms: Any
    spawn: Any
    assembler: Any
    action_state: Any
    blobs: Any
    media_sources: Any
    client: Any
    extra_model_clients: Any
    model_client_for: Any
    route_model: Any
    tier: Any
    browser: Any
    lineage: Any
    runner: Any
    skills: Any
    limits: Any
    look_runner: Any
    proactive_runner: Any
    summons_runner: Any


async def compose_core(
    *, cfg: Config, clock: Callable[[], datetime], op_clock: Callable[[], datetime],
    is_wall_clock: bool, metrics: Metrics, owner: StartupOwner,
    boot_config: BootConfig | None, eval_computer: ScopedEndpoint | None,
    loops: bool, refs: LateRefs,
) -> CoreWiring:
    """Wire channels, identity backend, SQL stores, computer runtime and observation stores."""
    plat_channels = channels(cfg=cfg, reload_files=lambda: refs.reload_files)
    owner.own_discord_control(plat_channels.discord_control)
    ident = identity(
        cfg=cfg, channel_directory=plat_channels.channel_directory, metrics=metrics,
        strict_boot=boot_config is not None,
    )
    refs.reload_files = ident.reload_files
    backend_wiring = await identity_backend(
        allowlist=ident.allowlist, cfg=cfg, metrics=metrics, persons=ident.persons,
        owner=owner, loops=loops, semantic_clock=None if is_wall_clock else clock,
        record=boot_config is not None,
    )
    engine = backend_wiring.database.engine
    await ident.reload_files.record_with(SqlRevisionStore(engine), boot_config=boot_config)
    if plat_channels.discord_control is not None:
        plat_channels.discord_control.attach_effects(
            memory_area.EffectRecorder(memory_area.wire.act_envelope(engine))
        )
    rec = build_record_store(
        cfg=cfg, engine=engine, metrics=metrics, access=backend_wiring.access,
        self_ids=lambda platform: refs.registry.own_ids(platform),
    )
    owner.own_record_store(rec.record_store)
    mobility = location_area.wire.stores(engine=engine, tz_name=cfg.analytics.tz_name).mobility
    rt_stores = runtime_stores(
        engine, metrics, lambda work: refs.background.spawn(work), keep_usage=is_wall_clock,
    )
    computer = await build_computer(
        allowlist=ident.allowlist, access=backend_wiring.access,
        background=lambda: refs.background, cfg=cfg, clock=clock,
        compute_jobs=rt_stores.compute_jobs, computer_context=lambda: refs.computer_context,
        engine=engine, metrics=metrics, op_clock=op_clock, owner=owner,
        eval_computer=eval_computer,
    )
    refs.computer_context = computer.computer_context
    obs = obs_stores(engine=engine)
    obs_store = observation(engine=engine).observation_store
    return CoreWiring(
        discord_bridge=plat_channels._discord_bridge,
        channel_directory=plat_channels.channel_directory,
        discord_box=plat_channels.discord_box, discord_control=plat_channels.discord_control,
        allowlist=ident.allowlist, reload_files=ident.reload_files, engine=engine,
        managed=backend_wiring.managed, access=backend_wiring.access,
        persons_view=backend_wiring.persons_view, custody=backend_wiring.custody,
        record_store=rec.record_store, mobility=mobility,
        compute_jobs=rt_stores.compute_jobs, tool_call_log_store=rt_stores.tool_call_log_store,
        usage=rt_stores.usage, audit_log=rt_stores.audit_log, computer=computer,
        reasoning_strip_store=obs.reasoning_strip_store, tag_trace_store=obs.tag_trace_store,
        observation_store=obs_store,
    )


def compose_content_and_voice(
    *, cfg: Config, clock: Callable[[], datetime], content_checks: bool,
    metrics: Metrics, core: CoreWiring, refs: LateRefs,
) -> ContentVoiceWiring:
    """Wire media index, documents, quotes, doctrine, speech/voice and summons inbox."""
    # Kept dynamic while `nora.media` stays outside strict mypy's package target.
    media_wire = importlib.import_module("nora.media").wire
    media_objects = media_wire.stores(engine=core.engine, metrics=metrics).media_objects
    documents_store = documents_area.wire.stores(engine=core.engine).documents_store
    route_client = location_area.wire.route(cfg=cfg).route_client
    ground = documents_area.wire.ground(
        cfg=cfg, content_checks=content_checks, doctrine_store=lambda: refs.doctrine_store,
    )
    document_readers = documents_area.wire.ClearedReaders(core.access, people_area.wire.lineage(
        core.allowlist, cfg, core.persons_view, access=core.access,
    ).lineage, refresh=core.allowlist.refresh)
    doc_service = documents_service_wiring(
        access=core.access, allowlist=core.allowlist,
        record_store=core.record_store, cfg=cfg, clock=clock,
        cognition_context_screen=ground.cognition_context_screen,
        readers=document_readers,
        content_checks=content_checks, documents_store=documents_store, engine=core.engine,
        media_objects=media_objects, metrics=metrics, persons=core.persons_view,
        route_client=route_client,
    )
    subagents_ctx = subagents_area.wire.subjects(
        cfg=cfg, clock=clock, compute_jobs=core.compute_jobs,
        document_service=doc_service.document_service, metrics=metrics,
    ).subagents_context
    media_join = media_wire.join(
        cfg, media_objects, metrics, names=room_picture_names(cfg, core.engine, core.access),
    ).media_join
    quote_window = conversation_area.wire.quote(
        record_store=core.record_store, cfg=cfg, metrics=metrics,
    ).quote_window
    decision_log = build_decision_log(
        allowlist=core.allowlist, clock=clock, engine=core.engine, metrics=metrics,
    ).decision_log
    speech = voice_area.wire.speech(
        _discord_bridge=core.discord_bridge, allowlist=core.allowlist, cfg=cfg,
        engine=core.engine, metrics=metrics,
    )
    doc_wiring = build_doctrine(cfg=cfg, content_checks=content_checks, metrics=metrics)
    refs.doctrine_store = doc_wiring.doctrine_store
    cloud_creds = shared_google_cloud_credentials(cfg)
    speaker = voice_area.wire.speaker(
        cfg=cfg, doctrine_store=doc_wiring.doctrine_store, metrics=metrics,
        cloud_credentials=cloud_creds,
    ).speaker
    v_rooms = voice_area.wire.rooms(
        _discord_bridge=core.discord_bridge, allowlist=core.allowlist,
        music_manager=speech.music_manager, voice_hub=speech.voice_hub,
        records=cfg.store.data_dir / "voice" / "operations.sqlite",
    )
    s_inbox = inbox(cfg=cfg, metrics=metrics)
    return ContentVoiceWiring(
        media_objects=media_objects, documents_store=documents_store, route_client=route_client,
        cognition_context_screen=ground.cognition_context_screen,
        document_readers=document_readers,
        document_service=doc_service.document_service,
        documents_context=doc_service.documents_context, subagents_context=subagents_ctx,
        media_join=media_join, quote_window=quote_window, decision_log=decision_log,
        discord_token=speech.discord_token, music_manager=speech.music_manager,
        voice_hub=speech.voice_hub, doctrine=doc_wiring.doctrine,
        doctrine_store=doc_wiring.doctrine_store, cloud_creds=cloud_creds, speaker=speaker,
        resolve_music_channel=v_rooms.resolve_music_channel, voice_events=v_rooms.voice_events,
        voice_guild_ids=v_rooms.voice_guild_ids, summons_inbox=s_inbox.summons_inbox,
        summons_wired=s_inbox.summons_wired,
    )


async def compose_platforms_and_models(
    *, cfg: Config, clock: Callable[[], datetime], history_as_of: Callable[[], datetime] | None,
    is_wall_clock: bool, metrics: Metrics, owner: StartupOwner, boot_config: BootConfig | None,
    loops: bool, core: CoreWiring, content: ContentVoiceWiring, refs: LateRefs,
    adapters_fn: Callable[..., Any] = adapters,
) -> PlatformsModelsWiring:
    """Wire platform adapters, background runtime, rosters, context assembler and model runners."""
    people_wire: Any = people_area.wire
    # Kept dynamic while `nora.media` stays outside strict mypy's package target.
    media_wire = importlib.import_module("nora.media").wire
    link_delivery = signal_link_delivery(
        cfg, memory_area.wire.act_envelope(core.engine),
        live=lambda: refs.registry.is_live("signal"),
    )
    plat_adapters = await adapters_fn(
        cfg=cfg, engine=core.engine, metrics=metrics, discord_box=core.discord_box,
        discord_token=content.discord_token, music_manager=content.music_manager,
        persons=core.persons_view, resolve_music_channel=content.resolve_music_channel,
        speaker=content.speaker, voice_guild_ids=content.voice_guild_ids,
        voice_hub=content.voice_hub, owner=owner,
        signal_consent=signal_link_consent(core.managed.services, link_delivery),
        access=core.access, loops=loops,
    )
    refs.registry = plat_adapters.registry
    dreamer_inst = instructions(cfg=cfg, metrics=metrics).dreamer_instructions
    rt_tasks = await tasks(
        cfg=cfg, channel_directory=core.channel_directory, engine=core.engine,
        reload_files=core.reload_files, owner=owner, loops=loops, custody=core.custody,
    )
    refs.background = rt_tasks.background
    plat_policies = policies(
        allowlist=core.allowlist, cfg=cfg, discord_control=core.discord_control,
        discord_token=content.discord_token, registry=plat_adapters.registry, metrics=metrics,
        engine=core.engine, record=boot_config is not None,
        as_of=None if is_wall_clock else clock,
    )
    rosters = with_member_lists(core.access, plat_policies.rosters, plat_adapters.registry)
    room_commands = people_wire.room_management(
        core.managed.services, rosters=rosters, own_ids=plat_adapters.registry.own_ids)
    onboarding_runner = onboarding(
        cfg=cfg, managed_services=core.managed.services,
        discord_control=core.discord_control, discord_token=content.discord_token,
    ).onboarding
    unit_rooms = people_wire.unit_rooms(allowlist=core.allowlist).unit_rooms
    shared = build_shared(
        access=core.access, managed=core.managed.services, allowlist=core.allowlist,
        record_store=core.record_store, background=rt_tasks.background, cfg=cfg, clock=clock,
        as_of=history_as_of, computer_context=core.computer.computer_context,
        documents_context=content.documents_context, documents_store=content.documents_store,
        engine=core.engine, screen=content.cognition_context_screen,
        media_join=content.media_join, metrics=metrics,
        observation_store=core.observation_store, persons=core.persons_view,
        presence_reader=plat_policies.presence_reader, quote_window=content.quote_window,
        registry=plat_adapters.registry, rosters=rosters,
        subagents_context=content.subagents_context, tag_trace_store=core.tag_trace_store,
        unit_rooms=unit_rooms,
    )
    m_sources = await media_wire.sources(cfg=cfg)
    owner.own_blobs(m_sources.blobs)
    m_lane = lane(cfg=cfg)
    owner.own_client(m_lane.client)
    owner.own_model_clients(m_lane.extra_model_clients)
    models = source(client=m_lane.client, route_model=m_lane.route_model, tier=m_lane.tier).models
    browser = computer_area.wire.browse(
        browser_manager=core.computer.browser_manager, cfg=cfg, computer=core.computer.computer,
        model_client_for=m_lane.model_client_for, route_model=m_lane.route_model,
    ).browser
    lineage = close_lines(
        (content.quote_window, content.document_service), core.access, rosters,
        plat_adapters.registry,
        people_wire.lineage(
            core.allowlist, cfg, core.persons_view, access=core.access,
        ).lineage,
    )
    content.document_readers.who_is_there = people_there(
        core.access, rosters, plat_adapters.registry)
    m_runner = build_runner(
        cfg=cfg, metrics=metrics, models=models, tier=m_lane.tier,
        learned=memory_area.wire.learned_skills(
            core.engine, core.access, lineage, zone=HER_ZONE),
        answers=rt_tasks.model_answers,
    )
    m_runners = runners(
        cfg=cfg, metrics=metrics, model_client_for=m_lane.model_client_for,
        skills=m_runner.skills, route_model=m_lane.route_model,
        summons_wired=content.summons_wired, tier=m_lane.tier,
    )
    return PlatformsModelsWiring(
        account=plat_adapters.account, adapter=plat_adapters.adapter,
        registry=plat_adapters.registry, dreamer_instructions=dreamer_inst,
        background=rt_tasks.background, debounce=rt_tasks.debounce, llm_state=rt_tasks.llm_state,
        model_answers=rt_tasks.model_answers, policy=plat_policies.policy,
        presence_reader=plat_policies.presence_reader, rosters=rosters,
        room_commands=room_commands, onboarding_runner=onboarding_runner, unit_rooms=unit_rooms,
        spawn=shared._spawn, assembler=shared.assembler, action_state=shared.action_state,
        blobs=m_sources.blobs, media_sources=m_sources.media_sources, client=m_lane.client,
        extra_model_clients=m_lane.extra_model_clients, model_client_for=m_lane.model_client_for,
        route_model=m_lane.route_model, tier=m_lane.tier, browser=browser, lineage=lineage,
        runner=m_runner.runner, skills=m_runner.skills, limits=m_runners.limits,
        look_runner=m_runners.look_runner,
        proactive_runner=m_runners.proactive_runner, summons_runner=m_runners.summons_runner,
    )
