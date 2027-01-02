"""Fire path wiring, compute-job recovery and the keeper of this process's compute-job leases."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from nora.app.compute_poller import ComputeJobPoller, keep_leases
from nora.app.compute_poller import recover as compute_poller_recover
from nora.app.fire import FirePath, proactive_occasion
from nora.domain.video import VIDEO_KIND
from nora.engagement.graph_context import EngagementGraph
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.compute_jobs import RENEW_SECONDS
from nora.obs.metrics import Metrics
from nora.policy import Policy

from .fire import FAILED_POLICY, lost_job_occasion

log = logging.getLogger("nora.app.composition")


async def _tell_about_lost_jobs(
    jobs: list[Any], speak: Any, slots: ConversationSlots, metrics: Metrics,
    policy: Policy, access: Any,
) -> None:
    """Close the promise each lost job left open, one room at a time."""
    for job in jobs:
        verdict = await access.permitted(
            platform=job.platform,
            conversation_id=job.conversation_id,
            person_id=job.requester_person_id,
        )
        if not verdict.allowed:
            log.warning(
                "lost compute job %s not told: %s is no longer allowed in %s",
                job.id,
                job.requester_person_id,
                job.conversation_id,
            )
            metrics.inc("nora_compute_lost_told_total", outcome=FAILED_POLICY)
            continue
        key = (job.platform, job.conversation_id)
        # `try_acquire`, the heartbeat's rule: a room already mid-turn is not
        # one to interrupt, and this is the least urgent thing the process does.
        hold = await slots.try_acquire(key)
        if hold is None:
            log.warning(
                "could not tell %s about a lost job: the room is mid-turn",
                job.conversation_id,
            )
            metrics.inc("nora_compute_lost_told_total", outcome="busy")
            continue
        try:
            outcome = await hold.run(speak(lost_job_occasion(job)))
            metrics.inc("nora_compute_lost_told_total", outcome=outcome)
        except Exception:
            log.exception("failed to tell %s about a lost job", job.conversation_id)
            metrics.inc("nora_compute_lost_told_total", outcome="failed_error")
        finally:
            await slots.release_and_dispatch(key)


def _durable_kinds(compute_backends: Any) -> frozenset[str]:
    """Video handles are the provider's task ids, so any process can poll and adopt them."""
    return frozenset({VIDEO_KIND}) if VIDEO_KIND in compute_backends else frozenset()


@dataclass(frozen=True)
class RecoverWiring:
    lost_jobs: Any


async def build_recover(
    clock: Any, compute_backends: Any, compute_jobs: Any, metrics: Any,
) -> RecoverWiring:

    # Recover even when compute is disabled so interrupted deliveries cannot remain stuck after a
    # configuration change.
    lost_jobs = await compute_poller_recover(
        store=compute_jobs,
        metrics=metrics,
        now=clock(),
        durable_kinds=_durable_kinds(compute_backends),
    )
    return RecoverWiring(lost_jobs=lost_jobs)


@dataclass(frozen=True)
class PathWiring:
    fire_path: Any


def path(
    access: Any, allowlist: Any, record_store: Any, background: Any, cfg: Any,
    clock: Any, decision_log: Any,
    doctrine_store: Any, limits: Any,
    lineage: Any, llm_state: Any, lost_jobs: Any, media_join: Any,
    metrics: Any,
    persons: Any, presence_reader: Any, preview_source: Any,
    proactive_runner: Any, quote_window: Any,
    reasoning_strip_store: Any, registry: Any, rosters: Any, runner: Any,
    shared: Any, slots: Any, tag_trace_store: Any, tool_call_log_store: Any,
    tool_registry: Any, graph: EngagementGraph, sending: Any,
) -> PathWiring:
    fire_path = None
    if cfg.compute.enabled:
        fire_path = FirePath(
            graph=graph, access=access, policy=allowlist, persons=persons,
            records=record_store, lineage=lineage, shared=shared, self_ids=registry.self_aliases(),
            media_join=media_join, quote_window=quote_window, doctrine_store=doctrine_store,
            metrics=metrics, runner=runner, proactive_runner=proactive_runner,
            adapters=dict(registry.adapters), registry=tool_registry,
            canary=cfg.doctrine.canary, display_name=cfg.doctrine.display_name,
            ai_peer=cfg.agent.name, context_window=cfg.store.context_window, limits=limits,
            defer_tools=cfg.llm.defer_tools, timeout_seconds=cfg.heartbeat.timeout_seconds,
            clock=clock, zone=ZoneInfo(cfg.cognition.timezone),
            rosters=rosters, preview_source=preview_source, llm_state=llm_state,
            tag_trace_store=tag_trace_store, tool_call_log_store=tool_call_log_store,
            reasoning_strip_store=reasoning_strip_store,
            event_registry={"proactive": proactive_occasion},
            standing_store_timeout_seconds=cfg.standing.store_timeout_seconds,
            decisions=decision_log, presence=presence_reader, sending=sending,
        )
    _path_lost_jobs(
        metrics, background, lost_jobs, slots, allowlist, fire_path, access)
    return PathWiring(fire_path=fire_path)


def _path_lost_jobs(
    metrics: Any, background: Any, lost_jobs: Any, slots: Any,
    allowlist: Any, fire_path: Any, access: Any,
) -> Any:
    """Tell each requester about lost jobs, off the caller's path."""
    if lost_jobs and fire_path is not None:
        # Spawned, never awaited — a boot must not wait on a model call, and
        # `BackgroundTasks` holds the strong reference, exactly as the
        # heartbeat and the poller do.
        background.spawn(
            _tell_about_lost_jobs(
                jobs=lost_jobs,
                speak=fire_path.speak,
                slots=slots,
                metrics=metrics,
                policy=allowlist,
                access=access,
            )
        )
    elif lost_jobs:
        # No fire path on this deployment, so there is no way to say it. Loud
        # rather than silent: somebody is still waiting on each of these.
        log.error(
            "%d compute job(s) lost with their owner and NOBODY CAN BE TOLD — "
            "this deployment wires no fire path (compute off)",
            len(lost_jobs),
        )
    return PathWiring(fire_path=fire_path)


@dataclass(frozen=True)
class ComputePollerWiring:
    poller: ComputeJobPoller | None = None
    # One recovery of the jobs whose process is gone, which the keeper makes on every pass.
    recover: Callable[[], Awaitable[None]] | None = None


def compute_poller(
    allowlist: Any, background: Any, blobs: Any, cfg: Any,
    clock: Any, compute_backends: Any, compute_jobs: Any, document_service: Any,
    fire_path: Any, media_objects: Any, metrics: Any, slots: Any,
    sending: Any, access: Any = None, persons: Any = None, nudges: Any = None,
) -> ComputePollerWiring:
    durable_kinds = _durable_kinds(compute_backends)
    # Any process that can open a job renews its leases, whether or not it polls: the keeper runs
    # in every configuration. It recovers only where a fire path can tell the person, and never
    # fails a video job, which a process with the video backend adopts.
    kept = frozenset({VIDEO_KIND})

    def tell(lost: list[Any]) -> None:
        _path_lost_jobs(metrics, background, lost, slots, allowlist, fire_path, access)

    async def recover() -> None:
        tell(await compute_poller_recover(
            store=compute_jobs, metrics=metrics, now=clock(), durable_kinds=kept))

    background.loop(keep_leases(
        store=compute_jobs, metrics=metrics, clock=clock, seconds=RENEW_SECONDS,
        durable_kinds=kept, tell=None if fire_path is None else tell,
    ))
    # Require an active fire path because completed jobs deliver as turns in their originating
    # conversation.
    if cfg.compute.enabled and fire_path is not None and compute_backends:
        compute_poller = ComputeJobPoller(
            store=compute_jobs,
            backends=compute_backends,
            documents=document_service if cfg.documents.enabled else None,
            # Store finished videos alongside generated images so media search can find both.
            blobs=blobs,
            media=media_objects,
            # `speak`, NOT `run`: `run` is the heartbeat's reminder-shaped
            # adapter and would need rows this occasion does not have.
            speak=fire_path.speak,
            sending=sending,
            # The SAME `slots` every other path into a conversation holds.
            # Two would be two locks and no serialisation at all.
            slots=slots,
            metrics=metrics,
            tick_seconds=cfg.compute.poll_tick_seconds,
            clock=clock,
            policy=allowlist,
            access=access,
            persons=persons,
            durable_kinds=durable_kinds,
            nudges=nudges,
        )
        background.loop(compute_poller.run())
        return ComputePollerWiring(compute_poller, recover)
    return ComputePollerWiring()
