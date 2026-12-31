"""Resolve settings once and supply collaborators to stages."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from nora.access import IdentityAccess
from nora.agent.dreamer import DreamerRuntime
from nora.agent.factory import ModelConnection
from nora.app.bridge_queue import BridgeRuntime
from nora.app.composition_platforms import adapters
from nora.app.composition_runtime_steps import (
    assemble_dependencies,
    compose_agent_surface,
    compose_capabilities,
    compose_fire_and_proactive,
    compose_loops_and_services,
)
from nora.app.composition_steps import (
    LateRefs,
    compose_content_and_voice,
    compose_core,
    compose_platforms_and_models,
)
from nora.app.composition_stores import build_otp
from nora.app.computer_sweeper import ComputerSessionSweeper
from nora.app.documents_service import DocumentService
from nora.app.draft_send import DraftSender
from nora.app.graph_observe import GraphObserve
from nora.app.lifecycle import StartupOwner
from nora.app.oauth_keepalive import OAuthKeepalive
from nora.app.otp import OtpService
from nora.app.plugins import plugin_skill_dirs
from nora.app.proactive_poller import ProactivePoller
from nora.app.social_expiry import StoryMediaExpiry
from nora.app.social_perception import SocialPerception
from nora.app.social_poller import SocialPoller
from nora.app.source_health import AdapterHealthRecorder
from nora.app.startup import StartupError  # noqa: F401 — boot surface for __main__
from nora.app.subagent_backend import SubagentBackend
from nora.app.wake_poller import WakePoller
from nora.config import Config
from nora.config.reload import BootConfig, ReloadFiles
from nora.doctrine.loader import Doctrine, DoctrineStore
from nora.domain.computer_vms import ScopedEndpoint
from nora.domain.documents import DocumentStore
from nora.domain.media_join import MediaJoin
from nora.domain.model_answers import ModelAnswers
from nora.domain.ports import BlobStore, ContextAssembler, EngagePolicy, Speaker
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.pipeline import EngagementPipeline
from nora.engagement.self_presence import PresenceReader
from nora.infra.computer.probe import ComputerdProbe
from nora.infra.sql.memory_embed import MemoryEmbedWorker
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.voice.hub import VoiceControllerHub
from nora.ingest.comprehension import MediaComprehension
from nora.ingest.pipeline import IngestPipeline
from nora.instructions.dreamer import DreamerInstructions
from nora.obs.health import LLMState
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.platform.bridge.client import BridgeAdapter
from nora.platform.discord.bridge_control import BridgeControlClient
from nora.platform.registry import AdapterRegistry
from nora.platform.signal.adapter import SignalAdapter
from nora.tag import Debounce
from nora.web.v1 import OperationRoute

from .dispatch import Dispatcher
from .fire import FirePath
from .runtime import BackgroundTasks

log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class Dependencies:
    """Expose only wired dependencies so stages cannot reach into unrelated settings."""

    record_store: SqlRecordStore
    persons: Persons
    access: IdentityAccess
    config_reload: ReloadFiles
    managed_services: Any
    link_holder: Any  # the link service that first accounts are claimed through, None with files
    managed_session: Any  # the managed backend's owned Ory session, closed at shutdown
    # The ONE media join, so `__main__` can hand the same instance to lazy adoption and the session
    # readers — the transcript builders this module does not construct itself.
    media_join: MediaJoin
    metrics: Metrics
    policy: EngagePolicy
    usage: Any
    audit_log: Any
    documents: DocumentStore
    document_service: DocumentService
    # Every file she holds, by its content; None when media custody is off.
    blobs: BlobStore | None
    assembler: ContextAssembler
    ingest: IngestPipeline
    engagement: EngagementPipeline
    dispatcher: Dispatcher
    #: The elected stream readers + work runner when any platform runs
    #: `mode = "bridge"`; `nora/__main__.py` spawns it like every other loop.
    bridge_runtime: BridgeRuntime | None
    onboarding: Any  # the managed-identity reconciler, None unless managed and declared
    #: Delivery of compute results, lost jobs and relays.
    fire_path: FirePath | None
    proactive_poller: ProactivePoller
    # Share the presence reader between tagged and scheduled turns.
    self_presence: PresenceReader
    #: The clock this graph runs on, named so a harness can ask for it.
    clock: Callable[[], datetime]

    adapter: SignalAdapter | BridgeAdapter | None  # None without Signal
    # Keep the concrete Signal adapter available for platform-specific callers alongside the full
    # registry.
    registry: AdapterRegistry
    account: str | None  # her Signal account; None while Signal tells none
    doctrine: Doctrine
    doctrine_store: DoctrineStore
    debounce: Debounce
    background: BackgroundTasks
    llm_state: LLMState
    model_answers: ModelAnswers
    client: ModelConnection
    model_clients: list[ModelConnection]
    dreamer_instructions: DreamerInstructions
    dreamer_runtime: DreamerRuntime | None
    # What instructions, config and code were in force when. The store only:
    # the daemon's `App.run` builds the recorder that writes through it, so
    # an eval subject composed from this graph records no loads of its own.
    revisions: SqlRevisionStore

    # `[speech.tts]`'s speaker, annotated with the
    # port like `record_store`/`memory` above. `None` unless `enabled` AND a provider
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
    # Only scoped computers need this lifecycle. Stop admission and release the journal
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
    # One-time codes (`nora.app.otp`): `None` unless `[otp] enabled`.
    otp: OtpService | None = None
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
    dropped_history: Any = None  # what is left in the history of tables a migration dropped
    discord_control: BridgeControlClient | None = None
    drafts: DraftSender | None = None
    slots: Any = None  # each room's one speaking slot
    job_results: Any = None  # the look for finished jobs, and the recovery of lost ones
    live_passes: Any = None  # the private door's line for live calls
    operator: Any = None  # what the private door serves the operator of the whole instance
    custody: Any = None  # what was given to her to connect with, where that can be done


def wall_clock() -> datetime:
    """The deployment's clock. THE default, and the only one production uses."""
    return datetime.now(UTC)


async def build_dependencies(
    cfg: Config,
    *,
    clock: Callable[[], datetime] = wall_clock,
    history_as_of: Callable[[], datetime] | None = None,
    operational_clock: Callable[[], datetime] | None = None,
    boot_config: BootConfig | None = None,
    eval_computer: ScopedEndpoint | None = None,
    graph_read_timeout_seconds: float | None = None,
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
    is_wall_clock = clock is wall_clock
    content_checks = cfg.content_checks.enabled
    plugin_skill_dirs(cfg, cfg.doctrine.dir.parent / "skills")  # a shared skill name stops here
    metrics = Metrics()
    refs = LateRefs()
    core = await compose_core(
        cfg=cfg, clock=clock, op_clock=op_clock, is_wall_clock=is_wall_clock,
        metrics=metrics, owner=owner, boot_config=boot_config,
        eval_computer=eval_computer, loops=loops, refs=refs,
    )
    content = compose_content_and_voice(
        cfg=cfg, clock=clock, content_checks=content_checks, metrics=metrics,
        core=core, refs=refs,
    )
    platforms = await compose_platforms_and_models(
        cfg=cfg, clock=clock, history_as_of=history_as_of, is_wall_clock=is_wall_clock,
        metrics=metrics, owner=owner, boot_config=boot_config, loops=loops,
        core=core, content=content, refs=refs, adapters_fn=adapters,
    )
    capabilities = await compose_capabilities(
        cfg=cfg, clock=clock, content_checks=content_checks, metrics=metrics,
        graph_read_timeout_seconds=graph_read_timeout_seconds,
        core=core, content=content, platforms=platforms, refs=refs,
        engagement_graph_cls=EngagementGraph,
    )
    agent = compose_agent_surface(
        cfg=cfg, clock=clock, content_checks=content_checks, metrics=metrics, owner=owner,
        core=core, content=content, platforms=platforms, capabilities=capabilities,
    )
    fire = await compose_fire_and_proactive(
        cfg=cfg, clock=clock, metrics=metrics, core=core, content=content,
        platforms=platforms, capabilities=capabilities, agent=agent, refs=refs,
    )
    runtime_loops = await compose_loops_and_services(
        cfg=cfg, clock=clock, content_checks=content_checks, is_wall_clock=is_wall_clock,
        metrics=metrics, owner=owner, loops=loops, core=core, content=content,
        platforms=platforms, capabilities=capabilities, agent=agent, build_otp_fn=build_otp,
    )
    return assemble_dependencies(
        Dependencies,
        cfg=cfg, clock=clock, op_clock=op_clock, content_checks=content_checks, metrics=metrics,
        core=core, content=content, platforms=platforms, capabilities=capabilities,
        agent=agent, fire=fire, runtime_loops=runtime_loops,
    )
