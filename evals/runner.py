"""Run one restored trial of one case through Nora's production front door.

Restore the database as of the case's moment, compose the production subject
over it with the semantic clock starting at that cut, send each stimulus through
the journaled front door, settle it on its owner, then project, check and judge.
Every refusal is an ERROR trial, never a skip and never a guess.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, aclosing, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from aiohttp import web
from opentelemetry import trace

from evals import recall, situation
from evals import window_stimulus as windows
from evals.case import OWNER_WAITS, Case, Message, Replay, Seed, Stimulus
from evals.checkpoint import checkpoint_database, checkpoint_start, save_trial_checkpoint
from evals.checks import CheckResult
from evals.checks import graph as graph_check
from evals.dispatch import Measured, dispatch, whole_trial
from evals.frontdoor import SETTLERS, Admitted, Settled, binding, settle_turn
from evals.journey_graph import Cause, JourneyGraph, wait_bound
from evals.judge import CanonicalJudge, JudgeResult, unavailable_cause
from evals.outcome import ERROR, PASS, UNKNOWN
from evals.plan import SUBJECT_PINS
from evals.projection import SEED_WRITTEN, UNSETTLED_SPANS, TrialProjection, project
from evals.projection_schema import EvidenceItem
from evals.receipt import (
    MEDIA_INPUT_UNREACHABLE,
    IndexCoverage,
    ReplaySource,
    checkpoint_source,
    index_coverage,
    media_gap,
    model_error,
    not_replayed_kinds,
    replay_sources,
    subject_identities,
    wire_usage,
)
from evals.replay_stimulus import read_replay
from evals.rollup import roll_up
from evals.rubrics import REGISTRY, Rubric, load_rubrics, rubric_for
from nora.domain.computer import is_eval_computer_scope
from nora.domain.run_budget import RunBudget, RunBudgetError, active_run_budget
from nora.subject.bridge_stubs import BridgeStubs, GuildChannels, discord_channels
from nora.subject.computer_dependency import EvalComputer
from nora.subject.decoder_admission import PinnedDecoders
from nora.subject.effects import effect_boundary, effect_scope
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.evidence import evidence_at
from nora.subject.journey import JourneyDriver
from nora.subject.media_custody import PASSWORD_ENV, USER_ENV, SandboxMediaCustody
from nora.subject.model_gateway import ModelGateway
from nora.subject.obtain import (
    SemanticClock,
    Subject,
    SubjectSpec,
    build_config,
    default_policy,
    moving_semantic_clock,
    obtain,
    subject_identity_backend,
    subject_memory_index,
    surface_tool_names,
)
from nora.subject.run_budget_transport import bounded_http_client
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_index import IndexCache, index_sandbox
from nora.subject.sandbox_registration import (
    RegisteredTemplates,
    require_file_identity,
    verify_saved_database_revision,
)
from nora.subject.sandbox_trial import verify_trial_cut
from nora.subject.saved_state import rewind_saved_state
from nora.subject.seed import seed_compute_job, seed_document
from nora.subject.transport import held_states
from nora.subject.window_mark import NOT_REPLAYED_KINDS
from nora.subject.window_run import unit_room_scope
from nora.subject.write_clock import prepare_trial_write_clock

_LOG = logging.getLogger(__name__)
#: Failures whose message is a fixed cause, never a private value.
_NAMED = (EvidenceError, RunBudgetError)


def _record_cadence_advance(
    clock: SemanticClock, stimulus_id: str, at: datetime, rule: str,
) -> None:
    advance = clock.advance_to(at)
    if advance > timedelta():
        evidence = current()
        assert evidence is not None
        evidence.record("stimulus.advanced", stimulus_id=stimulus_id,
                        seconds=advance.total_seconds(), rule=rule,
                        at_ms=int(at.timestamp() * 1000))


SubjectIdentityError = Literal["subject_served_model_missing", "subject_served_model_matches_judge"]


@dataclass(frozen=True, slots=True)
class Trial:
    """One trial's roll-up verdict and the evidence it was derived from."""
    verdict: str
    projections: tuple[TrialProjection, ...] = ()
    checks: tuple[CheckResult, ...] = ()
    judgments: tuple[JudgeResult, ...] = ()
    error: str | None = None
    usage: dict[str, int | None] = field(default_factory=dict)
    replays: tuple[ReplaySource, ...] = ()
    subject_served_models: tuple[str, ...] = ()
    subject_identity_error: SubjectIdentityError | None = None
    #: Why the trial measured nothing (see `evals.receipt.unmeasured`).
    unmeasured: str | None = None
    #: Restored graph-search index coverage by table.
    index_coverage: IndexCoverage | None = None
    #: Stimulus kinds omitted from window replay (never reported as PASS).
    not_replayed: tuple[str, ...] = ()
    window: bool = False  #: A unit-window trial: a world gap alone neither decides nor voids it.
    checkpoint: dict[str, Any] | None = None  #: The replay checkpoint the trial started from.


def _judge_unavailable(judged: tuple[JudgeResult, ...]) -> str | None:
    causes = (unavailable_cause(result) for result in judged)
    cause = next((cause for cause in causes if cause is not None), None)
    return None if cause is None else f"judge_unavailable:{cause}"


async def _write_seed(case: Case, subject: Subject, cut: datetime) -> tuple[int, int] | None:
    """Record successful seed writes before the first stimulus's evidence window closes."""
    if case.seed is None:
        return None
    evidence = current()
    assert evidence is not None
    cursor = evidence.cursor()
    for document in case.seed.documents:
        stored = await seed_document(subject, document_id=document.id, title=document.title,
                                     body=document.body)
        evidence.record(SEED_WRITTEN, store="documents", row_id=str(stored.summary.id),
                        created_by=stored.summary.created_by, written_by=stored.written_by,
                        at_ms=case.anchor.before_ms)
    first = case.stimuli[0].message if case.stimuli else None
    for job in case.seed.compute_jobs:
        stored_job = await seed_compute_job(
            subject, delivered=job.state == "delivered", report=job.report,
            document_ids=job.document_ids,
            requester=first.sender.person_id if isinstance(first, Message) else "eval",
            cut=cut,
        )
        evidence.record(SEED_WRITTEN, store="compute_jobs", row_id=str(stored_job.id),
                        created_by=stored_job.payload.get("created_by"),
                        state=stored_job.state.value,
                        completed_at=(stored_job.completed_at.isoformat()
                                      if stored_job.completed_at else None),
                        at_ms=case.anchor.before_ms)
    return cursor


async def _facts(
    case: Case, subject: Subject, cut: datetime, policy: str,
) -> tuple[EvidenceItem, ...]:
    """The case's declared fact resolvers, read through production's own readers."""
    if case.facts.keys() - {"snapshot_records", "presence_situation"}:
        raise ValueError("unknown fact resolver")
    facts = []
    if "snapshot_records" in case.facts:
        records = case.facts["snapshot_records"]
        if not isinstance(records, dict):
            raise ValueError("snapshot_records must be a mapping")
        held = await evidence_at(subject, at=cut, **records)
        facts.append(EvidenceItem("db:snapshot", recall.render(
            held, names={pid: ref.name for pid, ref in subject.deps.persons.by_person.items()},
            display_name=subject.cfg.doctrine.display_name,
            tz=ZoneInfo(subject.cfg.analytics.tz_name),
        )))
    presence = case.facts.get("presence_situation", False)
    if not isinstance(presence, bool):
        raise ValueError("presence_situation must be a boolean")
    if presence:
        platforms = subject.cfg.platforms
        enabled = (name for name in type(platforms).model_fields
                   if getattr(platforms, name).enabled)
        handles = situation.deployment_handles({"agent": {"handles": subject.cfg.agent.handles}})
        facts.append(EvidenceItem("db:situation", situation.facts(
            policy_toml=policy, room=subject.room,
            handles={**handles, **case.world.handles},
            states=held_states(enabled, case.world.transports),
            shown=None, tools=None, turn_lines=False, include_all_connections=True,
        )))
    return tuple(facts)


def _require(case: Case, subject: Subject) -> None:
    """Each required feature is a flag this deployment holds on, or a tool she is offered."""
    features = {"subagent": subject.cfg.subagent.enabled,
                "participation": subject.cfg.participation.enabled,
                "text_trigger": subject.cfg.engagement.trigger.enabled,
                "computer": bool(subject.environment and subject.environment.computer_endpoint)}
    features.update(dict.fromkeys(surface_tool_names(subject, engagement=True), True))
    if any(not features.get(name, False) for name in case.requires):
        raise EvidenceError("case requires an unknown or unavailable feature")


IMAGE_ENDPOINTS = (
    "image_gen.openai.base_url", "image_gen.xai.base_url", "image_gen.xai.issuer_url",
    "image_gen.openai_codex.base_url", "image_gen.openai_codex.issuer_url",
)


async def _image_provider_unavailable(_request: web.Request) -> web.Response:
    return web.Response(status=503, text="no image provider in evaluation")


async def _image_issuer_discovery(request: web.Request) -> web.Response:
    # Discovery names this stand-in's own token endpoint: an unreachable
    # discovery would make the lane fall back to the provider's real one.
    return web.json_response(
        {"token_endpoint": f"{request.scheme}://{request.host}/oauth2/token"})


def _applications(
    case: Case, cfg: Any, bridge: BridgeStubs,
    model: Callable[..., Awaitable[web.StreamResponse]] | None,
) -> tuple[dict[str, web.Application], Any]:
    """Every service binding of one trial: the world, the bridge stubs and the model."""
    platforms = {f"platforms.{name}.base_url": name for name in type(cfg.platforms).model_fields
                 if getattr(cfg.platforms, name).enabled}
    playback = case.world.http.playback()
    case.world.http.request_log = playback.request_log
    served: dict[str, str] = {}
    for path, service in playback.bindings.items():
        if path in platforms:
            if service in served:
                raise ValueError("a world service serves one platform")
            served[service] = platforms[path]

    def routes(platform: str, app: web.Application, *, fallback_handle: str | None = None,
               recorded: bool = False) -> None:
        direct = getattr(cfg.platforms, platform).mode == "direct"
        bridge.add_routes(platform, app, direct=direct, fallback_handle=fallback_handle,
                          recorded=recorded)

    apps = playback.applications(
        before=lambda service, app: (routes(served[service], app, recorded=True)
                                     if service in served else None))
    for path, platform in platforms.items():
        if path not in apps:
            apps[path] = app = web.Application()
            routes(platform, app, fallback_handle=situation.bridge_handle(platform))
    # The deployment's image providers and their OAuth issuers answer `unavailable`
    # unless the case world records them: a trial never spends production's
    # image quota or rotates its logins.
    unavailable = web.Application()
    unavailable.router.add_get("/.well-known/openid-configuration", _image_issuer_discovery)
    unavailable.router.add_route("*", "/{tail:.*}", _image_provider_unavailable)
    for path in IMAGE_ENDPOINTS:
        apps.setdefault(path, unavailable)
    model_paths = ("llm.base_url", *(f"providers.{name}.base_url" for name in cfg.providers))
    if model is not None:
        llm = web.Application()
        llm.router.add_post("/v1/chat/completions", model)
        apps.update(dict.fromkeys(model_paths, llm))
    elif set(model_paths).intersection(apps):
        raise EvidenceError("live model routes cannot bind to a recorded service")
    return apps, playback


class Runner:
    """The isolated execution inputs one experiment's trials share.

    `subject` carries the deployment's own composition inputs (config, policy,
    identity, overrides); the runner replaces only what a trial owns: the
    database, workdir, room, clock start and environment. `model` answers every
    model dispatch in offline trials. Live trials use the declared gateway.
    """

    def __init__(
        self, *, source_url: str, template_cut: datetime, subject: SubjectSpec,
        model: Callable[[web.Request], Awaitable[web.StreamResponse]],
        judge_model: str, budget: RunBudget, rubrics: Path = REGISTRY,
        wait_seconds: float = 60, template: str | None = None,
        served_judge_model: str | None = None,
        model_gateway: ModelGateway | None = None,
        embedder: EmbedderDependency | None = None, computer_scope: str | None = None,
        registered_templates: RegisteredTemplates | None = None,
        moments: tuple[datetime, ...] = (),
        revocation_authority_url: str | None = None,
        saved_database: str | None = None,
        build_sha: str | None = None,
    ) -> None:
        if saved_database is not None and (not saved_database.strip()
                                           or saved_database != saved_database.strip()):
            raise ValueError("saved_database must be a non-empty database name")
        self.source_url = source_url
        self._template_cut = template_cut
        self._moments = tuple(sorted(set(moments), reverse=True))
        self._revocation_authority_url = revocation_authority_url
        self.saved_database = saved_database
        self.build_sha = build_sha  # recorded on the checkpoints this run saves
        self.spec = subject
        self.model = model
        self.judge_model = judge_model
        self.served_judge_model = served_judge_model
        self._judge_stops: dict[str, str] = {}
        self._judge_scope = ""
        self.model_gateway = model_gateway
        self.embedder = embedder
        # Pinned from the harness's PATH before any trial guard opens (`decoder_admission`).
        self._decoders = PinnedDecoders.resolve()
        self.computer_scope = computer_scope
        self.budget = budget
        self.rubrics = rubrics
        self.wait_seconds = wait_seconds
        self.template = template
        self._registered_templates = registered_templates
        self._prepared_moments: dict[datetime, str] | None = None
        # One embedding per moment and seed: later draws apply the image, no embedder call.
        self._index_cache = IndexCache()
        self._preparation_error: Exception | None = None

    @cached_property
    def _discord_channels(self) -> GuildChannels | None:
        try:
            return discord_channels()
        except ValueError:
            raise EvidenceError("cutover registration: invalid Discord channel snapshot") from None

    async def prepare_moments(self, case: Case) -> None:
        """Prepare a plan's templates before opening any trial evidence."""
        if self.saved_database is None and any(s.window is not None for s in case.stimuli):
            self._preparation_error = EvidenceError("window stimuli require a saved database")
            return
        if self.saved_database is not None:
            try:
                await verify_saved_database_revision(self.source_url, self.saved_database)
            except Exception as exc:  # noqa: BLE001 -- the trials report the preparation error
                self._preparation_error = exc
            return
        templates = self._registered_templates
        assert templates is not None
        cut = datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC)
        try:
            self._prepared_moments = await self._moment_templates(templates, case, cut)
        except Exception as exc:  # noqa: BLE001 -- the trials report the preparation error
            self._preparation_error = exc

    async def _moment_templates(
        self, templates: RegisteredTemplates, case: Case, cut: datetime,
    ) -> dict[datetime, str]:
        moments = self._moments or tuple(sorted({self._template_cut, cut}, reverse=True))
        if cut not in moments or moments[0] != self._template_cut:
            raise EvidenceError("trial moment is missing from the template plan")
        room = (case.anchor.platform, case.anchor.conversation_id)
        root = await templates.get(
            self.source_url, self._template_cut, blank=self.template,
            policy=self.spec.policy or default_policy(room),
            identity=self.spec.identity, channels=self._discord_channels,
            model_id=subject_memory_index(self.spec).embedder_model,
        )
        chain = await templates.rewind_moments(self.source_url, root, moments)
        return dict(zip(moments, chain, strict=True))

    def judge_scope(self, scope: str) -> None:
        """Name the case the next trials belong to: one judge model, one stop, per case."""
        self._judge_scope = scope

    async def run(self, case: Case) -> Trial:
        """One trial; any refusal or failure is an ERROR trial.

        After an unavailable judge, no trial of its case starts: each is UNKNOWN.
        """
        declared_skipped = NOT_REPLAYED_KINDS if any(s.window for s in case.stimuli) else ()
        if (stopped := self._judge_stops.get(self._judge_scope)) is not None:
            return Trial(UNKNOWN, unmeasured=stopped, not_replayed=declared_skipped)
        evidence = current()
        if evidence is None:
            return Trial(ERROR, error="no evidence run is capturing", not_replayed=declared_skipped)
        cursor = evidence.cursor()
        token = active_run_budget.set(self.budget)
        try:
            with evidence.case(case.id, input={"version": case.version}, metadata={}):
                try:
                    self.budget.would_admit()
                    trial = await self._restore(case)
                    self.budget.finished()
                except Exception as exc:  # noqa: BLE001 -- the trial is the error boundary
                    if self.model_gateway is None:
                        _LOG.warning("evaluation trial failed", exc_info=True)
                    else:
                        _LOG.warning("evaluation trial failed: %s", type(exc).__name__)
                    detail = f": {exc}" if isinstance(exc, _NAMED) else ""
                    trial = Trial(ERROR, error=f"{type(exc).__name__}{detail}")
                if (stop := _judge_unavailable(trial.judgments)) is not None:
                    self._judge_stops[self._judge_scope] = stop
                    trial = replace(trial, verdict=UNKNOWN, unmeasured=stop)
                events = evidence.since(cursor)
                if trial.verdict != ERROR and model_error(events):
                    trial = replace(trial, verdict=ERROR, error="model_error")
                served = subject_identities(events)
                identity_error: SubjectIdentityError | None = None
                if self.served_judge_model is not None:
                    if self.served_judge_model in served:
                        identity_error = "subject_served_model_matches_judge"
                    elif None in served:
                        identity_error = "subject_served_model_missing"
                if identity_error is not None:
                    trial = replace(trial, verdict=ERROR, subject_identity_error=identity_error)
                coverage = index_coverage(events)
                # A judge stop is the more specific fact about why this trial is unmeasured.
                if (trial.verdict != ERROR and trial.unmeasured is None
                        and media_gap(case, coverage)):
                    trial = replace(trial, verdict=UNKNOWN, unmeasured=MEDIA_INPUT_UNREACHABLE)
                skipped = tuple(dict.fromkeys((*declared_skipped, *not_replayed_kinds(events))))
                trial = replace(trial, index_coverage=coverage, not_replayed=skipped)
                result_payload: dict[str, Any] = {"verdict": trial.verdict, "error": trial.error}
                if skipped:
                    result_payload["not_replayed"] = list(skipped)
                evidence.result(result_payload)
                return replace(trial, usage=wire_usage(events), replays=replay_sources(events),
                               subject_served_models=tuple(sorted(m for m in served if m)),
                               checkpoint=checkpoint_source(events))
        finally:
            active_run_budget.reset(token)

    async def _restore(self, case: Case) -> Trial:
        if self.saved_database is None and any(s.window is not None for s in case.stimuli):
            raise EvidenceError("window stimuli require a saved database")
        if "computer" in case.requires and not is_eval_computer_scope(self.computer_scope or ""):
            raise EvidenceError("case requires a reserved eval computer scope")
        if case.seed is not None and case.counterfactual is None:
            raise EvidenceError("seed requires counterfactual")
        if case.seed is not None and not isinstance(case.seed, Seed):
            raise EvidenceError("invalid case seed")
        rubrics = load_rubrics(self.rubrics)
        for row in case.expect:
            if row.judge is not None:
                rubric_for(rubrics, row.judge)
        require_file_identity(subject_identity_backend(self.spec))
        if self._preparation_error is not None:
            raise self._preparation_error
        cut = start = datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC)
        room = (case.anchor.platform, case.anchor.conversation_id)
        channels = self._discord_channels
        bridge = BridgeStubs(case.world.transports, case.world.handles, channels)
        async with AsyncExitStack() as stack:
            templates = self._registered_templates or RegisteredTemplates(
                stack, revocation_authority_url=self._revocation_authority_url)
            if self.saved_database is not None:
                source = self.saved_database
                if case.from_checkpoint is not None:
                    start = await checkpoint_start(self.source_url, case)
                    source = checkpoint_database(case.from_checkpoint)
                revision = await verify_saved_database_revision(self.source_url, source)
                started = time.monotonic()
                url = await stack.enter_async_context(
                    sandbox_database(self.source_url, template=source,
                                     name=templates.database_name(self.source_url)))
                startup = {"clone_seconds": time.monotonic() - started, "gate_seconds": 0.0}
                started = time.monotonic()
                await templates.refresh_trial_revocations(self.source_url, url)
                await templates.verify_trial(self.source_url, url)
                startup["revocation_seconds"] = time.monotonic() - started
                if (evidence := current()) is not None:
                    evidence.record("trial.saved_database", database=source,
                                    revision=revision)
                if case.from_checkpoint is None:
                    await rewind_saved_state(url, case.anchor.before_ms)
                await windows.prepare_called_replays(url, case, cut, bridge.handles)
                await windows.hide_window_deliveries(url, case, cut)
            else:
                moments = self._prepared_moments
                if moments is None:
                    moments = await self._moment_templates(templates, case, cut)
                if cut not in moments:
                    raise EvidenceError("trial moment is missing from the template plan")
                template = moments[cut]
                started = time.monotonic()
                url = await stack.enter_async_context(
                    sandbox_database(self.source_url, template=template,
                                     name=templates.database_name(self.source_url)))
                startup = {"clone_seconds": time.monotonic() - started}
                started = time.monotonic()
                await templates.verify_trial(self.source_url, url)
                startup["revocation_seconds"] = time.monotonic() - started
                started = time.monotonic()
                if templates.moment_verified_at_build(
                    self.source_url, template, cut, self._template_cut,
                ):
                    if (evidence := current()) is not None:
                        evidence.record("trial.cut", status="PASS", template=template,
                                        verification="verified at template build")
                else:
                    await verify_trial_cut(url, case.anchor.before_ms, self._template_cut)
                startup["gate_seconds"] = time.monotonic() - started
            workdir = stack.enter_context(TemporaryDirectory(prefix="nora-eval-trial-"))
            pins = SUBJECT_PINS.overrides()
            overrides = {key: value for key, value in (self.spec.overrides or {}).items()
                         if key not in pins}
            spec = replace(
                self.spec, database_url=url, workdir=Path(workdir), room=room,
                now=None, start=start, semantic_clock=None,
                overrides={**overrides, **bridge.overrides(), **pins, "obs.metrics.port": 0},
            )
            return await self._compose(case, spec, bridge, rubrics, start, startup)

    async def _index_restored(
        self, subject: Subject, custody: SandboxMediaCustody | None,
    ) -> None:
        index = subject.cfg.memory.index
        # Only a declared upstream passes the trial's egress guard; a recorded one embeds nothing.
        upstream = self.embedder.upstream if self.embedder is not None else None
        built = await index_sandbox(
            subject.database_url, source_url=self.source_url, model_id=index.embedder_model,
            projection="inherit",
            revocation_authority_url=self._revocation_authority_url,
            require_vectors=index.embed, cache=self._index_cache, embedder_url=upstream,
            media_custody=custody, decoders=self._decoders,
        )
        evidence = current()
        assert evidence is not None
        evidence.record("index.restored", summary=built.line(),
                        kinds={kind: c.counts() for kind, c in built.kinds})

    async def _compose(
        self, case: Case, spec: SubjectSpec, bridge: BridgeStubs,
        rubrics: dict[str, Rubric], cut: datetime, startup: dict[str, float],
    ) -> Trial:
        started = time.monotonic()
        cursor = evidence.cursor() if (evidence := current()) is not None else (0, 0)
        await prepare_trial_write_clock(spec.database_url)
        cfg = build_config(replace(spec, environment=IsolatedServices(
            database_url=spec.database_url, applications={},
            revocation_authority_url=self._revocation_authority_url)))
        policy = (spec.workdir / "policy.toml").read_text(encoding="utf-8")
        gateway = self.model_gateway
        if self.embedder is not None:
            self.embedder.verify(cfg.memory.index)
        # Media bytes are read only to embed them; absent custody leaves media unreachable.
        custody = (SandboxMediaCustody.configured(cfg.media, cfg.credentials)
                   if self.embedder is not None and self.embedder.upstream else None)
        if custody is not None and (evidence := current()) is not None:
            evidence.protect_credentials((os.environ[USER_ENV], os.environ[PASSWORD_ENV]))
        apps, playback = _applications(case, cfg, bridge, None if gateway else self.model)
        computer = None
        if "computer" in case.requires and self.computer_scope is not None:
            computer = await EvalComputer.from_config(self.computer_scope, cfg)
        environment = IsolatedServices(
            database_url=spec.database_url, applications=apps, redis=True, promote_denials=True,
            revocation_authority_url=self._revocation_authority_url,
            model_gateway=gateway, embedder=self.embedder, computer=computer,
            url_world=playback.url_world,
            media_custody_url=custody.url if custody is not None else None)
        playback.bind(environment)
        bridge.environment = environment
        async with aclosing(custody) if custody is not None else nullcontext(), environment:
            clock = moving_semantic_clock(cut)
            subject = await obtain(replace(
                spec, environment=environment, start=None, semantic_clock=clock))
            _require(case, subject)
            seed_cursor = await _write_seed(case, subject, cut)
            with clock.held():
                await self._index_restored(subject, custody)
            driver = JourneyDriver(subject)
            bridge.wire_actions(driver.runtime, driver.semantic_now_ms, case.world.actions)
            facts = await _facts(case, subject, cut, policy)
            base_url, api_key, model = (
                subject.cfg.endpoint("eval_judge", self.judge_model) if gateway else (
                    environment.urls["llm.base_url"] + "/v1", "local", self.judge_model))
            judge = CanonicalJudge(base_url=base_url, api_key=api_key, model=model,
                                   served_model=self.served_judge_model,
                                   client=bounded_http_client() if gateway else None)
            try:
                if (evidence := current()) is not None:
                    startup["compose_seconds"] = time.monotonic() - started
                    evidence.record("trial.startup", seconds=sum(startup.values()), **startup)
                measured = await self._drive(case, driver, facts, seed_cursor, clock)
                if isinstance(measured, Trial):
                    return measured
                checked, judged = await dispatch(
                    case.expect, measured, judge, rubrics, url_world=playback.url_world)
            finally:
                await judge.aclose()
        rows = list(measured.values())
        window = any(row.is_window for row in rows)
        verdict = roll_up(whole_trial(rows), checked, judged, window=window)
        failed = evidence is not None and model_error(evidence.since(cursor))
        await save_trial_checkpoint(self.source_url, self.build_sha, case, spec.database_url,
                                    clock(), passed=verdict == PASS and not failed)
        return Trial(verdict, tuple(cast(TrialProjection, row.projection) for row in rows),
                     checked, judged, window=window, unmeasured=next((
                         c.reason for c in checked if c.verdict == verdict == UNKNOWN), None))

    async def _drive(
        self, case: Case, driver: JourneyDriver, facts: tuple[EvidenceItem, ...],
        seed_cursor: tuple[int, int] | None, clock: SemanticClock,
    ) -> dict[str, Measured] | Trial:
        """Each stimulus in order, projected from its own window as it settles."""
        evidence = current()
        if evidence is None or not case.stimuli:
            raise EvidenceError("a trial needs a capturing run and a stimulus")
        tracer = trace.get_tracer(__name__)
        measured: dict[str, Measured] = {}
        admitted: Admitted | None = None
        rooms, direct_rooms = await unit_room_scope(driver.subject)
        graph = JourneyGraph(driver.engine, driver.subject.unit, driver.subject.room,
                             rooms=rooms, direct_rooms=direct_rooms)
        async with driver:
            scope = effect_scope(driver.subject)
            trial_cursor = evidence.cursor()
            for index, stimulus in enumerate(case.stimuli):
                is_window = stimulus.window is not None
                seconds = (wait_bound(driver.subject, stimulus.wait) if stimulus.wait
                           else wait_bound(driver.subject, "window") if is_window
                           else self.wait_seconds)
                cursor = (seed_cursor if index == 0 and seed_cursor is not None
                          else evidence.cursor())
                boundary = await effect_boundary(driver.engine, at=clock())
                with tracer.start_as_current_span("eval.stimulus") as span:
                    owner, settled = await self._stimulus(
                        case, driver, stimulus, index, admitted, graph, clock, seconds)
                    if stimulus.wait in OWNER_WAITS and settled.state == "declined_at_admission":
                        settled.record(driver, stimulus.id)
                        why = f"{stimulus.wait} blocked by admission: {settled.reason}"
                        return Trial(UNKNOWN, tuple(cast(TrialProjection, m.projection)
                                                    for m in measured.values()), unmeasured=why)
                    if owner is not None:
                        admitted = owner
                    cause = Cause.from_receipt(owner, settled)
                    captured_passes = await graph.record(
                        stimulus.id, cause, stimulus.capture, seconds, poll=not is_window)
                    if captured := {name: graph.ref(name).id for name in stimulus.capture}:
                        settled = replace(
                            settled, receipt={**settled.receipt, "captures": captured})
                    settled.record(driver, stimulus.id)
                    checks = {number: await graph_check(graph, row.spec, row.at, settled.receipt)
                              for number, row in enumerate(case.expect)
                              if row.at == stimulus.id and row.check == "graph"}
                tags = binding(owner, settled)
                if captured_passes:
                    tags["nora.tag_id"] = tags["wake.pass_id"] = captured_passes
                now_ms = driver.semantic_now_ms()
                until_ms = settled.receipt["until_ms"] if is_window else now_ms
                room_facts = (await windows.window_room_messages(driver, scope.rooms,
                    since_ms=settled.receipt["since_ms"], until_ms=until_ms) if is_window else ())
                projection = await self._project(
                    driver, cursor, span.get_span_context(), boundary, scope, facts + room_facts,
                    tags, trial_cursor if stimulus.wait in OWNER_WAITS else None, seconds=seconds)
                measured[stimulus.id] = Measured(
                    projection, now_ms, checks, is_window=is_window,
                    note_facts=await windows.judge_message_facts(
                        driver, scope.rooms, case, stimulus.id, until_ms))
        return measured

    async def _project(
        self, driver: JourneyDriver, cursor: tuple[int, int], root: Any, boundary: Any,
        scope: Any, facts: tuple[EvidenceItem, ...], bind: dict[str, str | tuple[str, ...]],
        span_cursor: tuple[int, int] | None = None, *, seconds: float | None = None,
    ) -> TrialProjection:
        """Project a settled stimulus; work rows settle just before their own spans end."""
        evidence = current()
        assert evidence is not None
        async with asyncio.timeout(self.wait_seconds if seconds is None else seconds):
            while True:
                try:
                    return await project(
                        evidence, cursor=cursor, root=root, engine=driver.engine,
                        boundary=boundary, effect_scope=scope, facts=facts, bind=bind,
                        span_cursor=span_cursor)
                except EvidenceError as exc:
                    if str(exc) != UNSETTLED_SPANS:
                        raise
                await asyncio.sleep(0.05)

    async def _stimulus(
        self, case: Case, driver: JourneyDriver, stimulus: Stimulus, index: int,
        admitted: Admitted | None, graph: JourneyGraph, clock: SemanticClock, seconds: float,
    ) -> tuple[Admitted | None, Settled]:
        """Start, enter or wait, and settle one stimulus; the caller holds its span."""
        evidence = current()
        assert evidence is not None
        stamp = driver.semantic_now_ms()
        advance = stimulus.advance
        if advance is not None:
            target: datetime | timedelta
            declared: dict[str, Any]
            if advance.by is not None:
                target = advance.by
                declared = {"by_seconds": target.total_seconds()}
            elif advance.due_of is not None:
                target = await graph.due_of(advance.due_of)
                declared = {"due_of": advance.due_of}
            else:
                raise EvidenceError("advance requires a target")
            evidence.record("stimulus.started", stimulus_id=stimulus.id,
                            input=declared, at_ms=stamp)
            try:
                instant = clock.advance(target)
            except (OverflowError, ValueError) as exc:
                raise EvidenceError("invalid or backward semantic advance") from exc
            return None, Settled("settled", {"advanced_to": instant.isoformat()})
        if stimulus.window is not None:
            if self.saved_database is None:
                raise EvidenceError("window stimuli require a saved database")
            advance_fn = partial(_record_cadence_advance, clock, stimulus.id)
            return None, await windows.run_window_stimulus(
                case, driver, stimulus, index, graph, clock,
                advance=advance_fn, timeout_seconds=seconds,
            )
        if stimulus.message is not None:
            return await self._admit(case, driver, stimulus, index, clock)
        wait = str(stimulus.wait)
        evidence.record("stimulus.started", stimulus_id=stimulus.id,
                        input={"wait": wait, "of": stimulus.of}, at_ms=stamp)
        seconds = await self._advance_for_wait(
            driver, stimulus, admitted, graph, clock, seconds)
        if wait in OWNER_WAITS:
            return None, await graph.wait(driver, wait, stimulus.of or "", seconds)
        if admitted is None:
            raise EvidenceError("a wait requires a message before it")
        try:
            return admitted, await SETTLERS[wait](driver, admitted, seconds)
        except TimeoutError as exc:
            raise EvidenceError(f"{wait}: settlement exceeded the configured bound") from exc

    @staticmethod
    async def _advance_for_wait(
        driver: JourneyDriver, stimulus: Stimulus, admitted: Admitted | None,
        graph: JourneyGraph, clock: SemanticClock, seconds: float,
    ) -> float:
        if stimulus.wait == "wake_closed" and admitted is None:
            raise EvidenceError("wake_closed: a wait requires a message before it")
        if stimulus.wait not in ("wake_closed", "proactive_settled"):
            return seconds
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        advance = partial(_record_cadence_advance, clock, stimulus.id)
        try:
            async with asyncio.timeout_at(deadline):
                if stimulus.wait == "wake_closed":
                    assert admitted is not None
                    await graph.wake_admission(driver, admitted, clock, advance)
                else:
                    admission = await graph.proactive_admission(driver, stimulus.of or "", clock())
                    if admission is not None:
                        advance(*admission)
        except TimeoutError:
            raise EvidenceError(
                f"{stimulus.wait}: cadence admission did not become available") from None
        return max(0, deadline - loop.time())

    async def _admit(
        self, case: Case, driver: JourneyDriver, stimulus: Stimulus,
        index: int, clock: SemanticClock,
    ) -> tuple[Admitted, Settled]:
        evidence = current()
        assert evidence is not None
        message = stimulus.message
        stamp = driver.semantic_now_ms()
        if (replay := isinstance(message, Replay)):
            recorded = await read_replay(
                self.source_url, case.anchor, message,
                revocation_authority_url=self._revocation_authority_url)
            stamp = recorded.message.timestamp
            at = datetime.fromtimestamp(stamp / 1000, UTC)
            clock.advance(max(at - clock(), timedelta()))
            declared = {"replay": message.source_id, "sha256": recorded.digest}
            envelope = recorded.envelope(driver, index)
        else:
            assert isinstance(message, Message)
            declared = {"from": message.sender.name, "text": message.text,
                        "mention": message.mention, "sent_ms": stamp}
            envelope = driver.message_envelope(
                message.sender, message.text, mention=message.mention,
                event_id=f"eval-{index}", stamp=stamp)
        evidence.record("stimulus.started", stimulus_id=stimulus.id, input=declared, at_ms=stamp)
        incoming, event, work = await driver.ingress_declared(envelope)
        admitted = Admitted(incoming, event, work)
        details = {} if replay else {"envelope": (event["payload"] or {}).get("envelope")}
        evidence.record("stimulus.admitted", stimulus_id=stimulus.id, event=event["id"],
                        state=event["state"], outcome=event.get("outcome"),
                        work=[(row["kind"], row["state"]) for row in work], **details)
        return admitted, await settle_turn(driver, admitted, self.wait_seconds)
