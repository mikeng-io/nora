"""Config, identity, database and shared-store wiring steps."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from nora.access import IdentityAccess
from nora.agent.catalog.groups import tool_names
from nora.app.audit_log import start_audit_log
from nora.app.composition_notifications import forget_devices
from nora.app.composition_recognition import names_in_rooms, recognition_erasers
from nora.app.given_keys import OutsideCustody, outside_custody
from nora.app.loop_nudges import LoopNudges
from nora.app.otp import OtpService
from nora.app.startup import StartupError
from nora.app.usage import start_usage
from nora.config.reload import ReloadFiles
from nora.doctrine.loader import DoctrineError, DoctrineStore
from nora.domain.compute import ComputeJobStore
from nora.domain.decision_log import DecisionLogRecorder
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.presence_circles import CircleRecord
from nora.domain.tool_call_log import ToolCallLogStore
from nora.infra.ory import OrySession, OrySignInError
from nora.infra.sql import SqlRecordStore, start_database
from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.decision_log import SqlDecisionLogStore
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.otp import SqlOtpStore
from nora.infra.sql.reasoning_strip import SqlReasoningStripStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.tag_traces import SqlTagTraceStore
from nora.infra.sql.tool_call_log import SqlToolCallLogStore
from nora.infra.sql.work_nudges import nudges_of, send_after_commit
from nora.infra.work_queue import work_queue
from nora.instructions.dreamer import DreamerInstructions
from nora.instructions.frontmatter import InstructionError
from nora.persons import PersonsError
from nora.policy import PolicyError

log = logging.getLogger("nora.app.composition")


@dataclass(frozen=True)
class IdentityWiring:
    allowlist: Any
    persons: Any
    reload_files: Any


def identity(
    cfg: Any, channel_directory: Any, metrics: Any, *, strict_boot: bool = False,
) -> IdentityWiring:

    try:
        reload_files = ReloadFiles(
            policy_path=cfg.policy_file,
            identity_path=cfg.identity_file,
            ai_peer=cfg.agent.name,
            metrics=metrics,
            policy_channels=channel_directory,
            strict_boot=strict_boot,  # the agent: a boot file that fails to read refuses start
            platforms_on=any(platform.enabled for _, platform in cfg.platforms),
        )
    except (PersonsError, PolicyError, ValueError) as exc:
        raise StartupError(f"identity/policy error: {exc}") from exc
    return IdentityWiring(
        allowlist=reload_files.policy, persons=reload_files.persons, reload_files=reload_files)


@dataclass(frozen=True)
class DatabaseWiring:
    engine: Any


def database(
    allowlist: Any, cfg: Any, metrics: Any, persons: Any,
    *, semantic_clock: Callable[[], datetime] | None = None, loops: bool = True,
) -> DatabaseWiring:
    database_url = cfg.credentials.get(cfg.store.database_url_env, "")
    if not database_url:
        raise StartupError(
            f"environment variable {cfg.store.database_url_env} is not set — "
            "the PostgreSQL URL (postgresql+asyncpg://…) must be injected by the "
            "host (DEC-8); refusing to start"
        )
    try:
        # Share the record engine with presence. Audit shutdown owns disposal for both.
        engine = start_database(
            database_url, migrate_at_start=cfg.store.migrate_at_start,
            keep_connections=cfg.store.keep_connections)
    except Exception as exc:
        raise StartupError(f"migration error: {exc}") from exc
    if semantic_clock is not None:
        bind_sql_clock(engine, semantic_clock)
    engine.update_execution_options(
        semantic_clock=semantic_clock,
        item_registration=SqlItemRegistration(
            RegistrationScope(allowlist, persons),
            RuntimeRevisions(cfg.model_dump(), allowlist, persons),
            emission=EmissionPolicy(cfg.cognition.wake.emission),
            clock=semantic_clock,
        ),
    )
    queue = None if loops else work_queue(cfg.work_queue)
    send_after_commit(engine, LoopNudges(semantic_clock, queue=queue) if semantic_clock
                      else LoopNudges(queue=queue))
    return DatabaseWiring(engine=engine)


@dataclass(frozen=True)
class RecordStoreWiring:
    record_store: Any


def build_record_store(
    cfg: Any, engine: Any, metrics: Any, *, self_ids: Any, access: IdentityAccess,
) -> RecordStoreWiring:

    import nora.memory as memory
    from nora.agent.delivery_acts import DeliveryActs

    registration = engine.get_execution_options().get("item_registration")
    record_store = SqlRecordStore(
        engine,
        max_per_conversation=cfg.store.max_per_conversation if cfg.store.prune_enabled else None,
        horizons=cfg.memory.retention.horizon_days,
        self_ids=self_ids,
        metrics=metrics,
        mention_persons=access.resolve_ref,
        direct_owner=access.direct_owner,
        registration=registration, device_notices=cfg.api.notifications.enabled,
        on_evidence_revoked=memory.wire.claim_support(
            engine, timezone=cfg.cognition.timezone,
        ).rebuild_revoked,
        delivery_acts=(
            DeliveryActs(
                memory.wire.act_envelope(engine), registration.scope, registration.revisions,
            )
            if registration is not None else None
        ),
    )
    return RecordStoreWiring(record_store=record_store)


@dataclass(frozen=True)
class RuntimeStoresWiring:
    compute_jobs: Any
    tool_call_log_store: Any
    #: None where the clock is not the wall clock: a replay spends for nobody's bill.
    usage: Any
    #: None likewise: what a replay does did not happen.
    audit_log: Any


def runtime_stores(
    engine: Any, metrics: Any, spawn: Any, *, keep_usage: bool,
) -> RuntimeStoresWiring:

    # Build the outbox unconditionally because boot recovery always needs the store.
    compute_jobs: ComputeJobStore = SqlComputeJobStore(engine)
    tool_call_log_store: ToolCallLogStore = SqlToolCallLogStore(engine)
    return RuntimeStoresWiring(compute_jobs=compute_jobs, tool_call_log_store=tool_call_log_store,
                               usage=start_usage(engine, metrics, spawn) if keep_usage else None,
                               audit_log=start_audit_log(engine, metrics, spawn)
                               if keep_usage else None)


@dataclass(frozen=True)
class ObsStoresWiring:
    reasoning_strip_store: Any
    tag_trace_store: Any


def obs_stores(engine: Any)-> ObsStoresWiring:

    # Reuse the existing engine for durable reasoning observations.
    reasoning_strip_store = SqlReasoningStripStore(engine)
    tag_trace_store = SqlTagTraceStore(engine)
    return ObsStoresWiring(
        reasoning_strip_store=reasoning_strip_store, tag_trace_store=tag_trace_store
    )


@dataclass(frozen=True)
class ObservationWiring:
    observation_store: Any


def observation(engine: Any)-> ObservationWiring:

    # Retain source observations even when cognition is disabled and no session wakes.
    observation_store = SqlObservationStore(
        engine, registration=engine.get_execution_options().get("item_registration"),
    )
    return ObservationWiring(observation_store=observation_store)


@dataclass(frozen=True)
class DecisionLogWiring:
    decision_log: Any


def build_decision_log(allowlist: Any, clock: Any, engine: Any, metrics: Any)-> DecisionLogWiring:

    # Share one unconditional log so all four writers record decisions consistently.
    decision_log = DecisionLogRecorder(
        store=SqlDecisionLogStore(engine),
        metrics=metrics,
        clock=clock,
        unit_of=lambda platform, conversation_id: (
            convo.unit
            if (convo := allowlist.conversation(platform, conversation_id)) is not None
            else None
        ),
    )
    return DecisionLogWiring(decision_log=decision_log)


@dataclass(frozen=True)
class DoctrineWiring:
    doctrine: Any
    doctrine_store: Any


def build_doctrine(
    cfg: Any, content_checks: Any, metrics: Any, *, reload: str | None = None,
) -> DoctrineWiring:
    """The doctrine store; `reload` replaces the configured mode for a process of its own."""
    # Wire speech only with an enabled provider and a usable key.
    try:
        doctrine_store = DoctrineStore(
            cfg.doctrine.dir,
            strict=cfg.doctrine.strict,
            reload=reload or cfg.doctrine.reload,
            canary=cfg.doctrine.canary,
            display_name=cfg.doctrine.display_name,
            trigger=cfg.engagement.trigger.text,
            language_hint=cfg.doctrine.language_hint,
            tool_names=tool_names(),
            metrics=metrics,
        )
        doctrine = doctrine_store.get(applies_to="tag")
    except DoctrineError as exc:
        raise StartupError(f"doctrine error: {exc}") from exc
    return DoctrineWiring(doctrine=doctrine, doctrine_store=doctrine_store)


@dataclass(frozen=True)
class InstructionsWiring:
    dreamer_instructions: Any


def instructions(cfg: Any, metrics: Any)-> InstructionsWiring:


    # The bind-mounted Dreamer corpus is validated at startup. Reloaded
    # objectives take effect on their next invocation.
    dreamer_instructions = DreamerInstructions(
        cfg.dreamer.dir,
        reload=cfg.dreamer.reload,
        strict=cfg.dreamer.strict,
        metrics=metrics,
    )
    try:
        dreamer_instructions.objective_names()
    except InstructionError as exc:
        raise StartupError(f"Dreamer instruction error: {exc}") from exc

    return InstructionsWiring(dreamer_instructions=dreamer_instructions)


def _otp_secret(cfg: Any) -> bytes:
    """The key the codes are hashed under, checked at boot."""
    name = cfg.otp.secret_env
    value: str = cfg.credentials.get(name, "").strip()
    if not value:
        raise StartupError(f"[otp] enabled = true but {name} is unset or empty; refusing to start")
    return value.encode()


def code_service(
    cfg: Any, engine: Any, *, secret: bytes, persons: Any, doctrine_store: Any, metrics: Any,
    adapters: Mapping[str, Any], records: Any, bindings: Any = None, registry: Any = None,
) -> OtpService:
    """The code service under the installation's key and caps, the same in every process that
    records a request or sends its code. `bindings` and `registry` are managed identity's."""
    return OtpService(
        store=SqlOtpStore(engine),
        bindings=bindings, registry=registry,
        persons=persons, adapters=adapters, records=records,
        doctrine_store=doctrine_store, canary=cfg.doctrine.canary, metrics=metrics,
        secret=secret, ttl=timedelta(seconds=cfg.otp.ttl_seconds),
        max_attempts=cfg.otp.max_attempts, max_per_hour=cfg.otp.max_per_hour,
        max_per_day=cfg.otp.max_per_day, clock=lambda: datetime.now(UTC),
        nudges=nudges_of(engine),
    )


def build_otp(
    record_store: Any, cfg: Any, doctrine_store: Any, engine: Any,
    metrics: Any, persons: Any, registry: Any, identity_services: Any = None,
) -> OtpService | None:
    if not cfg.otp.enabled:
        return None
    managed = identity_services if cfg.identity.backend == "managed" else None
    return code_service(
        cfg, engine, secret=_otp_secret(cfg), persons=persons, doctrine_store=doctrine_store,
        metrics=metrics, adapters=dict(registry.adapters), records=record_store,
        bindings=None if managed is None else managed.bindings,
        registry=None if managed is None else managed.registry,
    )


@dataclass(frozen=True)
class ManagedIdentityWiring:
    # `services`: the backend's ManagedServices — file reads the TOML pair and refuses managed
    # mutators. Managed only: `session`, the owned Ory HTTP session, closed at App shutdown, and
    # `ory`, what Ory's clients call with: that session, or one that signs each call.
    services: Any
    session: Any = None
    ory: OrySession | None = None


@dataclass(frozen=True)
class IdentityBackendWiring:
    """`database` + `managed` + the selected backend's `access` surface."""
    database: DatabaseWiring
    managed: ManagedIdentityWiring
    access: Any
    persons_view: Any
    custody: OutsideCustody | None = None


async def identity_backend(
    allowlist: Any, cfg: Any, metrics: Any, persons: Any, owner: Any = None,
    *, record: bool, semantic_clock: Callable[[], datetime] | None = None, loops: bool = True,
) -> IdentityBackendWiring:
    """Select one authority, building its database before identity services.

    Managed database wiring gets an empty descriptive view. Identity reads use
    the selected services; alias warming refuses startup if authority is unavailable.
    """
    from nora.access import EmptyPersons
    stores_database = database(
        allowlist=allowlist, cfg=cfg, metrics=metrics,
        persons=persons if cfg.identity.backend == "file" else EmptyPersons(),
        semantic_clock=semantic_clock, loops=loops,
    )
    from nora.app.audience import RecordingCircles

    managed = await managed_identity(
        cfg, persons, allowlist, stores_database.engine, owner=owner,
        # Rosters' rule: only a process booted with a config records, and never on a past clock.
        record_circles=RecordingCircles(
            SqlRevisionStore(stores_database.engine), metrics=metrics,
        ) if record and semantic_clock is None else None,
        keeps_rooms=record)
    access = managed.services.access
    import nora.memory as memory_area

    await access.refresh_aliases(ttl_seconds=0)
    memory_area.wire.tell_acquaintances(stores_database.engine, access)
    if not access.is_file_backend:
        stores_database.engine.update_execution_options(item_registration=SqlItemRegistration(
            RegistrationScope(allowlist, None, access=access),
            RuntimeRevisions(cfg.model_dump(), allowlist, None),
            emission=EmissionPolicy(cfg.cognition.wake.emission),
            clock=semantic_clock,
        ))
    return IdentityBackendWiring(
        database=stores_database,
        managed=managed,
        access=access,
        persons_view=access.persons_view(),
        custody=await outside_custody(cfg, stores_database.engine),
    )


async def managed_identity(
    cfg: Any, persons: Any, policy: Any, engine: Any, owner: Any = None,
    record_circles: CircleRecord | None = None, keeps_rooms: bool = False,
) -> ManagedIdentityWiring:
    """Choose one backend at boot so file and managed grants cannot mix. Both managed listeners
    must answer: a file fallback could silently serve stale permissions. Only Nora herself
    `keeps_rooms`; a command-line tool has seen none."""
    import nora.people as people_area

    _people_wire: Any = people_area.wire
    if cfg.identity.backend == "file":
        return ManagedIdentityWiring(
            services=names_in_rooms(cfg, _people_wire.file_services(persons, policy))
        )
    import aiohttp

    from nora.domain.managed import ObservationFreshness, OutcomeStatus, Verdict

    session = aiohttp.ClientSession()
    if owner is not None:
        owner.own_managed(session)
    try:
        ory = await _people_wire.ory_session(cfg.identity.managed, session)
        services = _people_wire.managed_services(
            managed=cfg.identity.managed, session=ory,
            policy=policy, engine=engine, credentials=cfg.credentials,
            circle_observations=circle_observations(cfg), record_circles=record_circles,
            recognition_erasers=recognition_erasers(), sessions_ended=forget_devices(engine),
            keeps_rooms=keeps_rooms,
            apps=tuple(app.client_id for app in cfg.api.named_apps()),
            freshness=ObservationFreshness(
                max_age_ms=int(
                    cfg.identity.onboarding.interval_seconds * 1000)),
        )
    except ValueError:
        await session.close()
        raise StartupError("managed identity credentials are unavailable") from None
    except OrySignInError as exc:
        await session.close()
        raise StartupError(str(exc)) from None
    # Probe through the ports themselves: Kratos answers `unknown_scope`
    # for an absent probe id when it is up; Keto answers a batch check
    # (denied for the probe id) when it is up. `unavailable` either side is refused.
    kratos = await services.registry.identity_state(external_id="boot-probe")
    if kratos.verdict is Verdict.UNAVAILABLE:
        await session.close()
        raise StartupError(
            "managed identity: Kratos admin listener unreachable — refusing "
            "to run half-wired"
        )
    if not await services.grants_reachable():
        await session.close()
        raise StartupError(
            "managed identity: Keto read listener unreachable — refusing to "
            "run half-wired"
        )
    if keeps_rooms:  # Nora herself, before she reads anybody's choice
        taken = await _people_wire.take_facts_from_sign_in(
            services, managed=cfg.identity.managed, session=ory, engine=engine,
            credentials=cfg.credentials)
        if taken.status is not OutcomeStatus.COMPLETE:
            await session.close()
            raise StartupError(
                "managed identity: what the sign-in service held of people was not taken over "
                f"({taken.detail}) — start again once it answers")
    return ManagedIdentityWiring(
        services=names_in_rooms(cfg, services), session=session, ory=ory)


def circle_observations(cfg: Any) -> Any:
    """The presence collector's current circles, or None when presence names no refresh URL."""
    from nora.infra.presence_circles import HttpCircleObservations

    if not cfg.presence.enabled or not cfg.presence.refresh_url:
        return None
    return HttpCircleObservations(base_url=cfg.presence.refresh_url,
        key=cfg.credentials.get(cfg.presence.directory_key_env, ""),
        circles=cfg.presence.managed_circle_ids,
        ttl_ms=int(max(cfg.presence.cadence_seconds, cfg.presence.cadence_still_seconds) * 2000))
