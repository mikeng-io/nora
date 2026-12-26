"""Resolve settings once and supply collaborators to stages."""

from __future__ import annotations

import functools
import importlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nora.access import IdentityAccess
from nora.agent.dreamer import (
    DreamerRuntime,
)
from nora.agent.factory import ModelConnection
from nora.agent.whereis import Circle
from nora.app.bridge_queue import BridgeRuntime
from nora.app.composition_agent import (
    backend,
    backends,
    backends_check,
    build_registry,
    desk,
    mcp,
)
from nora.app.composition_bridge import runtime
from nora.app.composition_computer import build_computer
from nora.app.composition_documents import service
from nora.app.composition_dreamer import enabled
from nora.app.composition_fire import (
    build_recover,
    compute_poller,
    path,
)
from nora.app.composition_loops import area_loops
from nora.app.composition_models import build_runner, lane, runners, source
from nora.app.composition_onboarding import onboarding
from nora.app.composition_pipelines import (
    build_dispatcher,
    build_engagement,
    build_graph_admission,
    build_ingest,
    build_shared,
)
from nora.app.composition_platforms import (
    adapters,
    channels,
    policies,
    presence_preflight,
    signal_link_consent,
    signal_link_delivery,
)
from nora.app.composition_proactive import build_proactive
from nora.app.composition_recognition import room_picture_names, with_member_lists
from nora.app.composition_runtime import build_slots, tasks
from nora.app.composition_skills import skill_dirs
from nora.app.composition_social import SummonsWiring, expiry, inbox, poller, summons
from nora.app.composition_stores import (
    build_audit,
    build_decision_log,
    build_doctrine,
    build_otp,
    identity,
    identity_backend,
    instructions,
    obs_stores,
    observation,
    runtime_stores,
)
from nora.app.composition_wake import build_wake
from nora.app.computer_sweeper import ComputerSessionSweeper
from nora.app.documents_service import DocumentService, room_label, rooms_named
from nora.app.draft_send import DraftSender, draft_sender
from nora.app.graph_observe import GraphObserve, graph_observe
from nora.app.lifecycle import StartupOwner
from nora.app.memory_routing import file_lookup, profile_scopes_of_person, workspaces_of_person
from nora.app.oauth_keepalive import OAuthKeepalive
from nora.app.otp import OtpService
from nora.app.plugins import plugin_skill_dirs
from nora.app.proactive_fire import FireAgent, FireRoom
from nora.app.proactive_poller import ProactivePoller
from nora.app.social_expiry import StoryMediaExpiry
from nora.app.social_perception import SocialPerception
from nora.app.social_poller import SocialPoller
from nora.app.source_health import AdapterHealthRecorder
from nora.app.startup import StartupError  # noqa: F401 — boot surface for __main__
from nora.app.subagent_backend import SubagentBackend
from nora.app.wake_poller import WakePoller
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import Config
from nora.config_reload import BootConfig, ReloadFiles
from nora.doctrine.loader import Doctrine, DoctrineStore
from nora.domain.computer_exports import ComputerExportStore
from nora.domain.computer_vms import ScopedEndpoint
from nora.domain.documents import DocumentStore, RoomKey
from nora.domain.media_join import MediaJoin
from nora.domain.model_answers import ModelAnswers
from nora.domain.ports import (
    BlobStore,
    ContextAssembler,
    EngagePolicy,
    MusicBridges,
    Speaker,
)
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.pipeline import EngagementPipeline
from nora.engagement.self_presence import PresenceReader
from nora.infra.computer.probe import ComputerdProbe
from nora.infra.embedder import LlamaEmbedder, fingerprint, model_file
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.memory_embed import MemoryEmbedWorker
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.infra.sql.work_nudges import nudges_of
from nora.infra.voice.hub import VoiceControllerHub
from nora.ingest.comprehension import MediaComprehension
from nora.ingest.pipeline import IngestPipeline
from nora.instructions.dreamer import DreamerInstructions
from nora.obs.health import LLMState
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.bridge.client import (
    BridgeAdapter,
)
from nora.platform.discord.bridge_control import BridgeControlClient
from nora.platform.registry import AdapterRegistry
from nora.platform.signal.adapter import SignalAdapter
from nora.policy import Policy
from nora.tag import Debounce
from nora.web.memory import SubjectClaims
from nora.web.v1 import OperationRoute

from .dispatch import Dispatcher
from .fire import (
    FirePath,
)
from .runtime import BackgroundTasks, ComputerLifecycle

log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class Dependencies:
    """Expose only wired dependencies so stages cannot reach into unrelated settings."""

    audit: SqlRecordStore
    persons: Persons
    access: IdentityAccess
    config_reload: ReloadFiles
    managed_services: Any
    managed_session: Any  # the managed backend's owned Ory session, closed at shutdown
    # The ONE media join, so `__main__` can hand the same instance to lazy adoption and the session
    # readers — the transcript builders this module does not construct itself.
    media_join: MediaJoin
    metrics: Metrics
    policy: EngagePolicy
    # Resolve guild speech to a recording room or None without exposing policy to the web layer.
    # The old portal's lookups of a person's workspaces, scopes and rooms, by the file's listings.
    # None under managed identity: each request there carries its own.
    workspaces_of: Callable[[str], tuple[str, ...]] | None
    profile_portal: SubjectClaims | None
    profile_screen: Callable[[str], str | None]
    profile_scopes_of: Callable[[str], tuple[tuple[str, str], ...]] | None
    # Share the publishing store and resolve current membership here because the portal cannot see
    # policy.
    documents: DocumentStore
    document_service: DocumentService
    rooms_of: Callable[[str], frozenset[RoomKey]] | None
    # (platform, conversation_id) -> the room's policy label, for the portal's document
    # rows; "" for a room the policy does not name.
    room_label: Callable[[str, str], str]
    # The content-addressed byte store, for the portal's picture route (a document names
    # its pictures by sha256). `None` when media custody is off: the route then answers
    # `unavailable`, never a picture.
    blobs: BlobStore | None
    # Limit exported artifact listings to rooms naming the viewer.
    artifacts: ComputerExportStore
    assembler: ContextAssembler
    ingest: IngestPipeline
    engagement: EngagementPipeline
    dispatcher: Dispatcher
    #: The elected stream readers + work runner when any platform runs
    #: `mode = "bridge"`; `nora/__main__.py` spawns it like every other loop.
    bridge_runtime: BridgeRuntime | None
    #: Managed-identity reconciler — None unless managed + collections declared.
    onboarding: Any
    #: Delivery of compute results, lost jobs and relays.
    fire_path: FirePath | None
    proactive_poller: ProactivePoller
    # Share the presence reader between tagged and scheduled turns.
    self_presence: PresenceReader
    #: The clock this graph runs on, named so a harness can ask for it.
    clock: Callable[[], datetime]

    adapter: SignalAdapter | BridgeAdapter
    # Keep the concrete Signal adapter available for platform-specific callers alongside the full
    # registry.
    registry: AdapterRegistry
    account: str | None  # her Signal account; None while Signal is degraded
    doctrine: Doctrine
    doctrine_store: DoctrineStore
    debounce: Debounce
    background: BackgroundTasks
    llm_state: LLMState
    model_answers: ModelAnswers
    client: ModelConnection
    model_clients: list[ModelConnection]
    # Share the tool's presence store and circles. None means presence is off or no circle exists.
    # The portal does not apply the per-room DisclosureGuard; it scopes reads to viewer circles.
    presence: PresenceStore | None
    presence_circles: Sequence[Circle]
    # Read-only analytics dashboard consumer over the SAME engine as audit and
    # presence. It has no independent lifecycle; audit closes the shared pool.
    mobility: SqlMobilityStore
    # Point the portal at the same skills directory as agent construction.
    skills_dir: list[Path]
    dreamer_instructions: DreamerInstructions
    dreamer_runtime: DreamerRuntime | None
    # What instructions, config and code were in force when. The store only:
    # the daemon's `App.run` builds the recorder that writes through it, so
    # an eval subject composed from this graph records no loads of its own.
    revisions: SqlRevisionStore

    # `[speech.tts]`'s speaker, annotated with the
    # port like `audit`/`memory` above. `None` unless `enabled` AND a provider
    # AND its key are all present; callers must behave correctly with `None`.
    speaker: Speaker | None
    voice_hub: VoiceControllerHub | None
    # What the private door takes for voice: what the wake gate heard, and, only where Nora holds
    # the connections herself, what their controllers report.
    woken_utterances: OperationRoute
    voice_events: OperationRoute | None
    # The graph wake poller.
    wake_poller: WakePoller | None = None
    # The sub-agent worker: `None` under `[subagent] enabled = false`, the
    # shipped default. The shutdown cancels the jobs in flight.
    subagent_backend: SubagentBackend | None = None
    # The computer session sweeper: `None`
    # unless `[computer] enabled`. `nora/__main__.py` spawns
    # `runtime.computer_sweep_loop` on it every `sweep_seconds`.
    computer_sweeper: ComputerSessionSweeper | None = None
    computer_sweep_seconds: float = 300.0
    # None leaves queue grants and scoped tab management disabled.
    computer_queue_runner: Any = None
    browser_manager: Any = None
    browser_sweep_seconds: float = 30.0
    # Only scoped computers need this lifecycle. Stop admission and release Redis and the journal
    # lock before SQL and audit teardown in both production and evals.
    computer_lifecycle: Any = None
    # The timed probe of computerd (`nora.infra.computer.probe`): `None`
    # unless `[computer] enabled`. `nora/__main__.py` spawns
    # `runtime.computer_probe_loop` on it.
    computer_probe: ComputerdProbe | None = None
    computer: Any = None  # for whoever has to end what it holds with a piece of work
    # Always record adapter health because source availability matters even without an acting
    # subsystem.
    health_recorder: AdapterHealthRecorder | None = None
    # One-time codes (`nora.app.otp`): `None` unless `[otp] enabled`, and then
    # `nora/__main__.py` mounts `/app/v1/otp/*` behind `otp_api_token`.
    otp: OtpService | None = None
    otp_api_token: str = ""
    # Keepalive needs generation enabled and at least one opted-in lane with a token.
    oauth_keepalive: OAuthKeepalive | None = None
    # The memory index's embedding worker: `None` under `[memory.index] embed =
    # false`, the default. `__main__` hands it to the memory drain loop.
    memory_embed: MemoryEmbedWorker | None = None
    graph_observe: GraphObserve | None = None
    # The social stream's poller: `None` unless `[social.poll] enabled`.
    # `nora/__main__.py` starts it; the eval subject, which composes the same
    # graph, does not.
    social_poller: SocialPoller | None = None
    # Its perception pass, started beside the poller when wired, as `recognition_loop` is.
    social_perception: SocialPerception | None = None
    recognition_loop: Any = None
    # Reads media a stopped process or an outage left unread; `nora/__main__.py` starts it.
    owed_readings: MediaComprehension | None = None
    # None unless story expiry and media custody are enabled; started even without the poller.
    story_expiry: StoryMediaExpiry | None = None
    area_loops: tuple[Any, ...] = ()
    lapsed_files: Any = None  # the cleaning of files no portal message took
    discord_control: BridgeControlClient | None = None
    managed_link_delivery: Any = None
    drafts: DraftSender | None = None
    slots: Any = None  # each room's one speaking slot
    job_results: Any = None  # the look for finished jobs, and the recovery of lost ones


def wall_clock() -> datetime:
    """The deployment's clock. THE default, and the only one production uses."""
    return datetime.now(UTC)


async def build_dependencies(
    cfg: Config,
    *,
    clock: Callable[[], datetime] = wall_clock, history_as_of: Callable[[], datetime] | None = None,
    operational_clock: Callable[[], datetime] | None = None, boot_config: BootConfig | None = None,
    eval_computer: ScopedEndpoint | None = None, graph_read_timeout_seconds: float | None = None,
    loops: bool = True,
) -> Dependencies:
    """Register acquisitions before the next await so failure or cancellation unwinds in shutdown
    order. Separate operational time so deadlines advance while eval time is frozen. Without
    `loops` nothing here waits for work, and no queue to read it from is needed."""
    return await StartupOwner.run(
        _compose_dependencies, cfg, clock=clock, operational_clock=operational_clock,
        eval_computer=eval_computer, graph_read_timeout_seconds=graph_read_timeout_seconds,
        boot_config=boot_config, history_as_of=history_as_of, loops=loops,
    )


async def _compose_dependencies(
    cfg: Config, *, clock: Callable[[], datetime], history_as_of: Callable[[], datetime] | None,
    operational_clock: Callable[[], datetime] | None, eval_computer: ScopedEndpoint | None,
    graph_read_timeout_seconds: float | None, owner: StartupOwner, boot_config: BootConfig | None,
    loops: bool,
) -> Dependencies:
    op_clock = operational_clock or clock
    content_checks = cfg.content_checks.enabled
    plugin_skill_dirs(cfg, cfg.doctrine.dir.parent / "skills")  # a shared skill name stops here
    metrics = Metrics()
    _computer_wire = importlib.import_module("nora.computer").wire
    _conversation_wire = importlib.import_module("nora.conversation").wire
    _documents_wire = importlib.import_module("nora.documents").wire
    _location_wire = importlib.import_module("nora.location").wire
    _media_wire = importlib.import_module("nora.media").wire
    memory_area = importlib.import_module("nora.memory")
    _memory_wire = memory_area.wire
    _people_wire = importlib.import_module("nora.people").wire
    _social_wire = importlib.import_module("nora.social").wire
    _subagents_wire = importlib.import_module("nora.subagents").wire
    _voice_wire = importlib.import_module("nora.voice").wire
    _platforms_channels = channels(cfg=cfg, reload_files=lambda: reload_files)
    _discord_bridge = _platforms_channels._discord_bridge
    channel_directory = _platforms_channels.channel_directory
    discord_box = _platforms_channels.discord_box
    discord_control = _platforms_channels.discord_control
    owner.own_discord_control(discord_control)
    _stores_identity = identity(cfg=cfg, channel_directory=channel_directory, metrics=metrics,
                                strict_boot=boot_config is not None)
    allowlist = _stores_identity.allowlist
    reload_files: ReloadFiles = _stores_identity.reload_files
    _stores_backend = await identity_backend(
        allowlist=allowlist, cfg=cfg, metrics=metrics, persons=_stores_identity.persons,
        owner=owner, loops=loops,
        semantic_clock=None if clock is wall_clock else clock, record=boot_config is not None)
    engine = _stores_backend.database.engine
    await reload_files.record_with(SqlRevisionStore(engine), boot_config=boot_config)  # before live
    _stores_managed = _stores_backend.managed
    access = _stores_backend.access
    persons_view = _stores_backend.persons_view
    if discord_control is not None:
        discord_control.attach_effects(memory_area.EffectRecorder(_memory_wire.act_envelope(engine)))
    registry: AdapterRegistry
    _stores_audit = build_audit(
        cfg=cfg, engine=engine, metrics=metrics, access=access,
        self_ids=lambda platform: registry.identity_for(platform).aliases
        if platform in registry.identities else frozenset(),
    )
    audit = _stores_audit.audit
    owner.own_audit(audit)
    _location_stores = _location_wire.stores(engine=engine)
    mobility = _location_stores.mobility
    _stores_runtime_stores = runtime_stores(engine=engine)
    compute_jobs = _stores_runtime_stores.compute_jobs
    tool_call_log_store = _stores_runtime_stores.tool_call_log_store
    background: BackgroundTasks
    computer_context: Any
    fire_path: FirePath | None
    proactive_poller: ProactivePoller
    _computer = await build_computer(
        allowlist=allowlist, access=access, background=lambda: background, cfg=cfg,
        clock=clock, compute_jobs=compute_jobs,
        computer_context=lambda: computer_context, engine=engine,
        metrics=metrics, op_clock=op_clock, owner=owner, eval_computer=eval_computer,
    )
    browser_manager = _computer.browser_manager
    computer = _computer.computer
    computer_admission = _computer.computer_admission
    computer_context = _computer.computer_context
    computer_events = _computer.computer_events
    computer_leases = _computer.computer_leases
    computer_probe = _computer.computer_probe
    computer_queue_runner = _computer.computer_queue_runner
    computer_scope_for = _computer.computer_scope_for
    computer_sessions = _computer.computer_sessions
    computer_task_backend = _computer.computer_task_backend
    _stores_obs_stores = obs_stores(engine=engine)
    reasoning_strip_store = _stores_obs_stores.reasoning_strip_store
    tag_trace_store = _stores_obs_stores.tag_trace_store
    _stores_observation = observation(engine=engine)
    observation_store = _stores_observation.observation_store
    _media_stores = _media_wire.stores(engine=engine, metrics=metrics)
    media_objects = _media_stores.media_objects
    _documents_stores = _documents_wire.stores(engine=engine)
    documents_store = _documents_stores.documents_store
    _location_route = _location_wire.route(cfg=cfg)
    route_client = _location_route.route_client
    _documents_ground = _documents_wire.ground(
        access=access, allowlist=allowlist,
        cfg=cfg,
        content_checks=content_checks,
        doctrine_store=lambda: doctrine_store)
    cognition_context_screen = _documents_ground.cognition_context_screen
    cognition_shared_document_room = _documents_ground.cognition_shared_document_room
    _documents_service = service(
        access=access, managed=_stores_managed.services,
        allowlist=allowlist,
        audit=audit,
        cfg=cfg,
        clock=clock,
        cognition_context_screen=cognition_context_screen,
        cognition_shared_document_room=cognition_shared_document_room,
        content_checks=content_checks,
        documents_store=documents_store,
        engine=engine,
        media_objects=media_objects,
        metrics=metrics,
        persons=persons_view,
        route_client=route_client)
    document_service = _documents_service.document_service
    documents_context = _documents_service.documents_context
    _subagents_subjects = _subagents_wire.subjects(
        cfg=cfg, clock=clock, compute_jobs=compute_jobs, document_service=document_service,
        metrics=metrics)
    subagents_context = _subagents_subjects.subagents_context
    media_join = _media_wire.join(cfg, media_objects, metrics, names=room_picture_names(
        cfg, engine, access)).media_join
    quote_window = _conversation_wire.quote(audit=audit, cfg=cfg, metrics=metrics).quote_window
    _stores_decision_log = build_decision_log(
        allowlist=allowlist, clock=clock, engine=engine, metrics=metrics
    )
    decision_log = _stores_decision_log.decision_log
    _voice_speech = _voice_wire.speech(
        _discord_bridge=_discord_bridge, allowlist=allowlist, cfg=cfg,
        engine=engine, metrics=metrics)
    discord_token, music_manager, voice_hub = (
        _voice_speech.discord_token, _voice_speech.music_manager, _voice_speech.voice_hub)
    _stores_doctrine = build_doctrine(cfg=cfg, content_checks=content_checks, metrics=metrics)
    doctrine = _stores_doctrine.doctrine
    doctrine_store: DoctrineStore = _stores_doctrine.doctrine_store
    from nora.infra.google.cloud_auth import shared_google_cloud_credentials
    _cloud_creds = shared_google_cloud_credentials(cfg)
    _voice_speaker = _voice_wire.speaker(
        cfg=cfg, doctrine_store=doctrine_store, metrics=metrics, cloud_credentials=_cloud_creds)
    speaker = _voice_speaker.speaker
    _voice_rooms = _voice_wire.rooms(
        _discord_bridge=_discord_bridge, allowlist=allowlist, music_manager=music_manager,
        voice_hub=voice_hub, records=cfg.store.data_dir / "voice" / "operations.sqlite")
    resolve_music_channel = _voice_rooms.resolve_music_channel
    voice_events = _voice_rooms.voice_events
    voice_guild_ids = _voice_rooms.voice_guild_ids
    _social_inbox = inbox(cfg=cfg, metrics=metrics)
    summons_inbox = _social_inbox.summons_inbox
    summons_wired = _social_inbox.summons_wired
    link_delivery = signal_link_delivery(cfg, _memory_wire.act_envelope(engine),
                                         live=lambda: registry.is_live("signal"))
    _platforms_adapters = await adapters(
        cfg=cfg, engine=engine, metrics=metrics,
        discord_box=discord_box,
        discord_token=discord_token,
        music_manager=music_manager,
        persons=persons_view,
        resolve_music_channel=resolve_music_channel,
        speaker=speaker,
        voice_guild_ids=voice_guild_ids,
        voice_hub=voice_hub,
        owner=owner,
        signal_consent=signal_link_consent(_stores_managed.services, link_delivery),
        access=access, loops=loops,
    )
    account, adapter = _platforms_adapters.account, _platforms_adapters.adapter
    registry = _platforms_adapters.registry
    _stores_instructions = instructions(cfg=cfg, metrics=metrics)
    dreamer_instructions = _stores_instructions.dreamer_instructions
    _runtime_tasks = await tasks(
        cfg=cfg, channel_directory=channel_directory, engine=engine,
        reload_files=reload_files, owner=owner, loops=loops,
    )
    background = _runtime_tasks.background
    debounce = _runtime_tasks.debounce
    llm_state = _runtime_tasks.llm_state
    _platforms_policies = policies(
        allowlist=allowlist, cfg=cfg, discord_control=discord_control,
        discord_token=discord_token, registry=registry, metrics=metrics, engine=engine,
        record=boot_config is not None, as_of=None if clock is wall_clock else clock,
    )
    policy = _platforms_policies.policy
    presence_reader = _platforms_policies.presence_reader
    rosters = with_member_lists(access, _platforms_policies.rosters, registry)
    room_commands = _people_wire.room_management(_stores_managed.services, rosters=rosters)
    onboarding_runner = onboarding(
        cfg=cfg, managed_services=_stores_managed.services,
        discord_control=discord_control, discord_token=discord_token).onboarding
    _people_unit_rooms = _people_wire.unit_rooms(allowlist=allowlist)
    unit_rooms = _people_unit_rooms.unit_rooms
    _pipelines_shared = build_shared(
        access=access, managed=_stores_managed.services,
        allowlist=allowlist,
        audit=audit,
        background=background,
        cfg=cfg,
        clock=clock,
        as_of=history_as_of,
        computer_context=computer_context,
        documents_context=documents_context, documents_store=documents_store,
        engine=engine, screen=cognition_context_screen,
        media_join=media_join,
        metrics=metrics,
        observation_store=observation_store,
        persons=persons_view,
        presence_reader=presence_reader,
        quote_window=quote_window,
        registry=registry,
        rosters=rosters,
        subagents_context=subagents_context,
        tag_trace_store=tag_trace_store,
        unit_rooms=unit_rooms,
    )
    _spawn = _pipelines_shared._spawn
    assembler = _pipelines_shared.assembler
    _media_sources = await _media_wire.sources(cfg=cfg)
    blobs = _media_sources.blobs
    owner.own_blobs(blobs)
    media_sources = _media_sources.media_sources
    _models_lane = lane(cfg=cfg)
    client = _models_lane.client
    extra_model_clients = _models_lane.extra_model_clients
    owner.own_client(client)
    owner.own_model_clients(extra_model_clients)
    model_client_for = _models_lane.model_client_for
    route_model = _models_lane.route_model
    tier = _models_lane.tier
    _models_source = source(client=client, route_model=route_model, tier=tier)
    models = _models_source.models
    _browse_wiring = _computer_wire.browse(
        browser_manager=browser_manager, cfg=cfg, computer=computer,
        model_client_for=model_client_for, route_model=route_model,
    )
    browser = _browse_wiring.browser
    lineage = _people_wire.lineage(allowlist, cfg, persons_view, access=access).lineage
    _models_runner = build_runner(cfg=cfg, metrics=metrics, models=models, tier=tier,
                                  learned=_memory_wire.learned_skills(engine, access, lineage),
                                  answers=_runtime_tasks.model_answers)
    runner = _models_runner.runner
    _models_runners = runners(
        cfg=cfg, metrics=metrics, model_client_for=model_client_for, skills=_models_runner.skills,
        route_model=route_model, summons_wired=summons_wired, tier=tier,
    )
    limits = _models_runners.limits
    proactive_runner = _models_runners.proactive_runner
    summons_runner = _models_runners.summons_runner
    _media_describers = _media_wire.describers(
        _spawn=_spawn,
        blobs=blobs,
        cfg=cfg,
        content_checks=content_checks,
        engine=engine,
        extra_model_clients=extra_model_clients,
        media_objects=media_objects,
        metrics=metrics,
        model_client_for=model_client_for,
        route_model=route_model,
        tier=tier,
    )
    comprehension = _media_describers.comprehension
    media_descriptions = _media_describers.media_descriptions
    sticker_reader = _media_describers.sticker_reader
    transcriber = _media_describers.transcriber
    vision_client = _media_describers.vision_client
    _runtime_slots = build_slots(background=background, cfg=cfg, policy=allowlist, engine=engine)
    slots = _runtime_slots.slots
    _pipelines_ingest = build_ingest(
        _spawn=_spawn,
        access=access,
        allowlist=allowlist,
        audit=audit,
        blobs=blobs,
        cfg=cfg,
        comprehension=comprehension,
        media_objects=media_objects,
        media_sources=media_sources,
        metrics=metrics,
        policy=policy,
        sticker_reader=sticker_reader,
        transcriber=transcriber,
    )
    ingest = _pipelines_ingest.ingest
    _media_search = _media_wire.search(cfg=cfg)
    fetch_client = _media_search.fetch_client
    search_client = _media_search.search_client
    _sc = _social_wire.clients(
        allowlist=allowlist, cfg=cfg, persons=persons_view, metrics=metrics, clock=clock,
        act_envelope=_memory_wire.act_envelope(engine), access=access,
        recorded_items=_memory_wire.recorded_social_items(engine, clock, access),
        public_writer=lambda: _social_summons.own_comments,
        not_followed=lambda: social_poller.not_followed() if social_poller else (),
    )
    social_client, social_subjects = _sc.social_client, _sc.social_subjects
    _people_steam = _people_wire.steam(cfg=cfg)
    steam_client = _people_steam.steam_client
    _location_presence = _location_wire.presence(
        cfg=cfg, engine=engine, metrics=metrics, persons=persons_view, access=access)
    presence_circles = _location_presence.presence_circles
    presence_store = _location_presence.presence_store
    _media_images = _media_wire.images(cfg=cfg, metrics=metrics, cloud_credentials=_cloud_creds)
    image_generator, image_refs_allowed = (
        _media_images.image_generator, _media_images.image_refs_allowed)
    oauth_keepalive, preview_source = _media_images.oauth_keepalive, _media_images.preview_source
    _location_refresh = _location_wire.refresh(cfg=cfg, presence_store=presence_store)
    refresher = _location_refresh.refresher
    _location_geocoder = _location_wire.geocoder(cfg=cfg, engine=engine)
    geocoder = _location_geocoder.geocoder
    _agent_backends = backends()
    compute_backends = _agent_backends.compute_backends
    _media_video = _media_wire.video(
        cfg=cfg, clock=clock, compute_backends=compute_backends,
        compute_jobs=compute_jobs, metrics=metrics,
    )
    video_desk = _media_video.video_desk
    _computer_settings = _computer_wire.settings(cfg=cfg)
    computer_settings = _computer_settings.computer_settings
    _computer_exports = _computer_wire.exports(engine=engine)
    computer_exports = _computer_exports.computer_exports
    _agent_mcp = mcp(cfg=cfg)
    mcp_tool_groups = _agent_mcp.mcp_tool_groups
    version_manifest = _agent_mcp.version_manifest
    _conversation_reactions = _conversation_wire.reactions(
        cfg=cfg, content_checks=content_checks, doctrine_store=doctrine_store, metrics=metrics
    )
    giphy_client = _conversation_reactions.giphy_client
    reaction_picker = _conversation_reactions.reaction_picker
    relay = (await _conversation_wire.relay(
        access=access, allowlist=allowlist, cfg=cfg, content_checks=content_checks, engine=engine,
        fire_path=lambda: fire_path, metrics=metrics, presence_reader=presence_reader, slots=slots,
    )).relay
    _voice_platforms = _voice_wire.platforms(
        _discord_bridge=_discord_bridge,
        cfg=cfg,
        discord_control=discord_control,
        music_manager=music_manager,
        registry=registry,
        resolve_music_channel=resolve_music_channel,
        voice_guild_ids=voice_guild_ids,
        voice_hub=voice_hub,
    )
    discord_presence = _voice_platforms.discord_presence
    music_bridge = MusicBridges(voice=_voice_platforms.music_bridge, group=importlib.import_module(
        "nora.music").wire.chat(
            engine, member_units=access.member_units, canonical_person=access.canonical_person,
            effects=memory_area.EffectRecorder(_memory_wire.act_envelope(engine)),
        ) if cfg.api.public.enabled else None)
    voice_presence = _voice_platforms.voice_presence
    _agent_desk = desk(
        cfg=cfg, clock=clock, compute_jobs=compute_jobs, document_service=document_service
    )
    subagent_desk = _agent_desk.subagent_desk
    graph_assembler, graph_reads = _memory_wire.configured_graph_context(
        engine, access, lineage, embed=cfg.memory.index.embed, metrics=metrics,
        embedder_url=cfg.memory.index.embedder_url, embedder_model=cfg.memory.index.embedder_model,
        search_titles=cfg.memory.index.search_titles)
    revisions = engine.get_execution_options()["item_registration"].revisions
    graph_admission = build_graph_admission(
        _memory_wire, dreamer_instructions, cfg, engine, access, persons_view,
        allowlist, doctrine_store, content_checks, metrics, slots, model_client_for,
        skills=_models_runner.skills)
    engagement_graph = EngagementGraph(
        access, _memory_wire.message_graph_ids(engine, access, lineage), graph_assembler,
        timeout_seconds=12 if graph_read_timeout_seconds is None else graph_read_timeout_seconds,
    )
    _agent_registry = build_registry(
        allowlist=allowlist, blobs=blobs,
        browser=browser, browser_manager=browser_manager,
        cfg=cfg,
        clock=clock, computer=computer, computer_admission=computer_admission,
        computer_context=computer_context,
        computer_scope_for=computer_scope_for, computer_events=computer_events,
        computer_exports=computer_exports, computer_leases=computer_leases,
        computer_sessions=computer_sessions, computer_settings=computer_settings,
        content_checks=content_checks,
        discord_presence=discord_presence, profile_reader=graph_assembler,
        document_service=document_service, engine=engine,
        fetch_client=fetch_client, geocoder=geocoder,
        giphy_client=giphy_client, image_generator=image_generator,
        image_refs_allowed=image_refs_allowed,
        lineage=lineage, mcp_tool_groups=mcp_tool_groups,
        media_descriptions=media_descriptions,
        media_join=media_join,
        media_objects=media_objects,
        graph_retrieval=graph_reads,
        engagement_graph_retrieval=graph_reads,
        intention_admission=graph_admission,
        metrics=metrics,
        mobility=mobility,
        music_bridge=music_bridge,
        observation_store=observation_store, persons=persons_view,
        presence_circles=presence_circles,
        presence_reader=presence_reader,
        presence_store=presence_store,
        reaction_picker=reaction_picker,
        refresher=refresher,
        relay=relay,
        route_client=route_client,
        room_management=room_commands,
        search_client=search_client,
        social_client=social_client, social_actions=_sc.social_actions,
        steam_client=steam_client, managed=_stores_managed.services,
        subagent_desk=subagent_desk,
        version_manifest=version_manifest,
        video_desk=video_desk,
        vision_client=vision_client, voice_presence=voice_presence,
    )
    tool_registry = _agent_registry.tool_registry
    _agent_subagent_backend = backend(
        access=access,
        acts=_memory_wire.act_envelope(engine),
        room_unit=engine.get_execution_options()["item_registration"].scope.room_unit,
        audit=audit, nudges=nudges_of(engine),
        cfg=cfg,
        clock=clock,
        compute_backends=compute_backends,
        compute_jobs=compute_jobs,
        computer_admission=computer_admission,
        computer_scope_for=computer_scope_for,
        metrics=metrics,
        model_client_for=model_client_for,
        persons=persons_view,
        registry=registry,
        rosters=rosters,
        route_model=route_model,
        subagent_desk=subagent_desk,
        subagents_context=subagents_context,
        tier=tier,
        tool_registry=tool_registry,
    )
    subagent_backend = _agent_subagent_backend.subagent_backend
    owner.own_subagent(subagent_backend)
    _computer_dispatch = _computer_wire.dispatch(
        access=access,
        allowlist=allowlist,
        audit=audit,
        compute_backends=compute_backends,
        computer_queue_runner=computer_queue_runner,
        computer_scope_for=computer_scope_for,
        computer_task_backend=computer_task_backend,
        metrics=metrics,
        persons=persons_view,
        registry=registry,
        rosters=rosters,
        tool_registry=tool_registry,
    )
    _agent_backends_check = backends_check(cfg=cfg, compute_backends=compute_backends)
    _platforms_presence_preflight = presence_preflight(
        allowlist=allowlist,
        background=background,
        content_checks=content_checks,
        metrics=metrics,
        persons=persons_view,
        presence_circles=presence_circles,
        presence_store=presence_store,
        registry=registry,
        rosters=rosters, access=access,
    )
    _pipelines_engagement = build_engagement(
        access=access,
        allowlist=allowlist,
        assembler=assembler,
        audit=audit,
        background=background,
        cfg=cfg,
        clock=clock,
        debounce=debounce,
        graph=engagement_graph,
        decision_log=decision_log,
        doctrine_store=doctrine_store,
        limits=limits,
        llm_state=llm_state,
        metrics=metrics,
        persons=persons_view,
        preview_source=preview_source,
        reasoning_strip_store=reasoning_strip_store,
        registry=registry,
        room_commands=room_commands,
        rosters=rosters,
        runner=runner,
        slots=slots,
        tag_trace_store=tag_trace_store,
        tier=tier,
        tool_call_log_store=tool_call_log_store, tool_registry=tool_registry, engine=engine,
    )
    engagement = _pipelines_engagement.engagement
    _fire_recover = await build_recover(
        clock=clock, compute_backends=compute_backends, compute_jobs=compute_jobs, metrics=metrics)
    lost_jobs = _fire_recover.lost_jobs
    _fire_path = path(
        access=access,
        graph=engagement_graph,
        allowlist=allowlist,
        audit=audit,
        background=background,
        cfg=cfg,
        clock=clock,
        decision_log=decision_log,
        doctrine_store=doctrine_store,
        limits=limits,
        lineage=lineage,
        llm_state=llm_state,
        lost_jobs=lost_jobs,
        media_join=media_join,
        metrics=metrics,
        persons=persons_view,
        presence_reader=presence_reader,
        preview_source=preview_source,
        proactive_runner=proactive_runner,
        quote_window=quote_window,
        reasoning_strip_store=reasoning_strip_store,
        registry=registry,
        rosters=rosters,
        runner=runner,
        shared=_pipelines_shared.action_state,
        slots=slots,
        tag_trace_store=tag_trace_store,
        tool_call_log_store=tool_call_log_store,
        tool_registry=tool_registry,
    )
    fire_path = _fire_path.fire_path
    proactive_poller = build_proactive(
        _memory_wire, engine, cfg.heartbeat, clock, slots,
        FireRoom(access, audit, persons_view, quote_window, presence_reader, allowlist,
                 registry.adapters, rosters, preview_source, documents_context),
        FireAgent(proactive_runner, tool_registry, doctrine_store, cfg.doctrine.canary,
                  cfg.doctrine.display_name, cfg.store.context_window, limits,
                  cfg.llm.defer_tools, cfg.heartbeat.timeout_seconds, metrics,
                  revisions, tool_call_log_store, reasoning_strip_store),
        graph_assembler,
    )
    _fire_compute_poller = compute_poller(
        allowlist=allowlist,
        background=background,
        blobs=blobs,
        cfg=cfg,
        clock=clock,
        compute_backends=compute_backends,
        compute_jobs=compute_jobs,
        document_service=document_service,
        fire_path=fire_path,
        media_objects=media_objects,
        metrics=metrics, slots=slots,
        access=access, persons=persons_view, nudges=nudges_of(engine),
    )
    _social_summons: SummonsWiring = summons(
        background=background, cfg=cfg, clock=clock,
        content_checks=content_checks,
        doctrine_store=doctrine_store,
        engine=engine,
        limits=limits,
        metrics=metrics,
        persons=persons_view,
        registry=registry,
        social_subjects=social_subjects,
        summons_inbox=summons_inbox,
        summons_runner=summons_runner,
        summons_wired=summons_wired,
        tier=tier,
        tool_registry=tool_registry,
    )
    _social_poller = poller(
        allowlist=allowlist,
        blobs=blobs,
        cfg=cfg,
        comprehension=comprehension,
        engine=engine,
        media_objects=media_objects,
        metrics=metrics, access=access, admission=graph_admission,
        persons=persons_view,
        social_subjects=social_subjects,
    )
    social_perception = _social_poller.social_perception
    social_poller: SocialPoller | None = _social_poller.social_poller
    _social_expiry = expiry(blobs=blobs, cfg=cfg, engine=engine, metrics=metrics)
    story_expiry = _social_expiry.story_expiry
    _pipelines_dispatcher = build_dispatcher(
        background=background,
        engagement=engagement,
        ingest=ingest,
        room_command=room_commands.is_command,
    )
    dispatcher = _pipelines_dispatcher.dispatcher
    _bridge_runtime = await runtime(
        access=access,
        allowlist=allowlist,
        cfg=cfg,
        engagement=engagement, engine=engine,
        ingest=ingest, metrics=metrics,
        observation_store=observation_store,
        onboarding=onboarding_runner,
        persons=persons_view, loops=loops,
        registry=registry, slots=slots,
        owner=owner, audit=audit, hold_files=_media_wire.portal_custody(engine, blobs=blobs),
        room_command=room_commands.is_command,
    )
    bridge_runtime = _bridge_runtime.bridge_runtime
    _dreamer_wiring = enabled(
        allowlist=allowlist,
        audit=audit,
        cfg=cfg,
        dreamer_instructions=dreamer_instructions,
        metrics=metrics,
        model_client_for=model_client_for,
        # The dream surface's sync Persons reads get the selected backend's
        # view — absent under managed, never a stale file answer.
        persons=persons_view,
        reasoning_strip_store=reasoning_strip_store,
        registry=registry,
        rosters=rosters,
        route_model=route_model,
        tier=tier,
        tool_registry=tool_registry,
        access=access,
    )
    dreamer_runtime = _dreamer_wiring.dreamer_runtime
    wake_poller = build_wake(
        cfg, dreamer_runtime, dreamer_instructions, engine, access, lineage, allowlist,
        graph_admission, graph_assembler, audit, presence_reader, documents_context,
        document_service,
        cognition_context_screen, graph_reads, metrics, clock, rosters, registry, content_checks,
        media_join, review=_dreamer_wiring.review, reviser=_dreamer_wiring.reviser,
        lookup_source=_dreamer_wiring.dream_tools, replaying=clock is not wall_clock,
        positions=presence_store,
    )
    _stores_otp = build_otp(
        audit=audit, cfg=cfg, doctrine_store=doctrine_store, engine=engine, metrics=metrics,
        persons=persons_view, registry=registry, identity_services=_stores_managed.services,
    )
    otp = _stores_otp.otp
    otp_api_token = _stores_otp.otp_api_token
    _computer_sweeper = _computer_wire.sweeper(
        cfg=cfg,
        computer=computer,
        computer_events=computer_events,
        computer_leases=computer_leases,
        computer_sessions=computer_sessions,
        metrics=metrics,
    )
    computer_sweeper = _computer_sweeper.computer_sweeper
    return Dependencies(
        config_reload=reload_files, discord_control=discord_control,
        audit=audit, persons=persons_view, access=access,
        managed_services=_stores_managed.services, managed_session=_stores_managed.session,
        managed_link_delivery=link_delivery,
        metrics=metrics,
        media_join=media_join,
        policy=policy,
        assembler=assembler,
        ingest=ingest,
        engagement=engagement,
        woken_utterances=_voice_wire.woken(
            cfg, bridge_runtime.store, dispatcher.on_message, _voice_room_of(allowlist)),
        workspaces_of=file_lookup(access, workspaces_of_person, allowlist),
        profile_portal=_memory_wire.subject_claims(engine, access=access).read,
        profile_screen=cognition_context_screen,
        profile_scopes_of=file_lookup(access, profile_scopes_of_person, allowlist),
        documents=documents_store,
        document_service=document_service,
        rooms_of=file_lookup(access, rooms_named, allowlist),
        room_label=functools.partial(room_label, allowlist),
        blobs=blobs,
        artifacts=computer_exports,
        dispatcher=dispatcher,
        adapter=adapter,
        registry=registry,
        bridge_runtime=bridge_runtime,
        onboarding=onboarding_runner,
        fire_path=fire_path,
        proactive_poller=proactive_poller,
        self_presence=presence_reader,
        clock=clock,
        account=account,
        doctrine=doctrine,
        doctrine_store=doctrine_store,
        debounce=debounce,
        background=background,
        llm_state=llm_state, model_answers=_runtime_tasks.model_answers,
        client=client,
        model_clients=extra_model_clients,
        presence=presence_store,
        presence_circles=presence_circles,
        mobility=mobility,
        skills_dir=skill_dirs(cfg),
        dreamer_instructions=dreamer_instructions,
        dreamer_runtime=dreamer_runtime,
        revisions=SqlRevisionStore(engine),
        speaker=speaker,
        voice_hub=voice_hub,
        voice_events=voice_events,
        wake_poller=wake_poller,
        subagent_backend=subagent_backend,
        computer_sweeper=computer_sweeper,
        computer_sweep_seconds=cfg.computer.sessions.sweep_interval_seconds,
        computer_queue_runner=computer_queue_runner,
        browser_manager=browser_manager,
        browser_sweep_seconds=cfg.computer.scoped.browser_sweep_seconds,
        computer_lifecycle=(
            ComputerLifecycle(
                runner=computer_queue_runner,
                manager=browser_manager,
                sessions=computer_sweeper,
                session_seconds=cfg.computer.sessions.sweep_interval_seconds,
                metrics=metrics,
                sweep_seconds=cfg.computer.scoped.browser_sweep_seconds,
            )
            if computer_queue_runner is not None
            else None
        ),
        computer_probe=computer_probe, computer=computer,
        health_recorder=AdapterHealthRecorder(
            log=SqlSourceHealthLog(engine), clock=lambda: clock().timestamp(), metrics=metrics,
            timeout_seconds=cfg.cognition.store_timeout_seconds,
        ),
        otp=otp, otp_api_token=otp_api_token, slots=slots, job_results=_fire_compute_poller,
        drafts=draft_sender(
            cfg, relay=relay, access=access, registry=registry, records=audit,
            doctrine_store=doctrine_store, metrics=metrics, content_checks=content_checks),
        oauth_keepalive=oauth_keepalive,
        social_poller=social_poller,
        social_perception=social_perception, recognition_loop=_social_poller.recognition_loop,
        story_expiry=story_expiry, owed_readings=comprehension,
        area_loops=area_loops(
            cfg, engine, access, allowlist, _stores_managed, metrics, blobs, rosters),
        lapsed_files=_media_wire.lapsed_files(engine, blobs=blobs),
        graph_observe=graph_observe(engine, clock, metrics, _media_search.watch_client,
            operational_clock=op_clock, analytics=cfg.analytics, graph_reads=(access, lineage),
            room_slots=WakeRoomSlots(allowlist, slots), delivery_rooms=graph_admission.rooms),
        memory_embed=(
            MemoryEmbedWorker(
                engine, LlamaEmbedder(cfg.memory.index.embedder_url),
                model=fingerprint(cfg.memory.index.embedder_model),
                model_file=model_file(cfg.memory.index.embedder_model),
                batch=cfg.memory.index.embed_batch,
                metrics=metrics, units=allowlist.unit_workspaces, blobs=blobs,
                media_inputs=_memory_wire.read_media_inputs,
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
