from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from nora.app.compute_poller import ComputeJobPoller
from nora.app.compute_poller import recover as compute_poller_recover
from nora.app.fire import FirePath, proactive_occasion
from nora.app.fire_engagement import AmbientEngagement
from nora.domain.video import VIDEO_KIND
from nora.engagement.slots import ConversationSlots
from nora.obs.metrics import Metrics
from nora.policy import Policy

from .fire import FAILED_POLICY, lost_job_occasion

"""Fire path, gate and trigger wiring."""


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
        if not slots.try_acquire(key):
            log.warning(
                "could not tell %s about a lost job: the room is mid-turn",
                job.conversation_id,
            )
            metrics.inc("nora_compute_lost_told_total", outcome="busy")
            continue
        try:
            outcome = await speak(lost_job_occasion(job))
            metrics.inc("nora_compute_lost_told_total", outcome=outcome)
        except Exception:
            log.exception("failed to tell %s about a lost job", job.conversation_id)
            metrics.inc("nora_compute_lost_told_total", outcome="failed_error")
        finally:
            slots.release_and_dispatch(key)


@dataclass(frozen=True)
class RecoverWiring:
    lost_jobs: Any


async def build_recover(
    clock: Any, compute_backends: Any, compute_jobs: Any, metrics: Any,
) -> RecoverWiring:

    # The Dispatcher is built LATE, below the fire path — the participation
    # trigger it may carry needs `fire_path.speak`, which does not exist yet
    # here. Nothing between here and there consumes it.

    # Compute-job boot recovery, ALSO unconditional, and for the SAME reason — deliberately
    # NOT behind `cfg.compute.enabled`: a deployment that crashes mid-delivery and then
    # flips `[compute] enabled=false` would otherwise leave any `FIRING` `ComputeJob` row…
    lost_jobs = await compute_poller_recover(
        store=compute_jobs,
        metrics=metrics,
        now=clock(),
        # A video row's handle is the provider's task id, not memory: when the video backend
        # is wired its pending rows are polled again rather than swept as lost.
        durable_kinds=(frozenset({VIDEO_KIND}) if VIDEO_KIND in compute_backends else frozenset()),
    )
    return RecoverWiring(lost_jobs=lost_jobs)


@dataclass(frozen=True)
class PathWiring:
    fire_path: Any


def path(
    access: Any, allowlist: Any, audit: Any, background: Any, cfg: Any,
    clock: Any, computer_context: Any, decision_log: Any,
    doctrine_store: Any, documents_context: Any, limits: Any,
    lineage: Any, llm_state: Any, lost_jobs: Any, media_join: Any,
    metrics: Any,
    participation_runner: Any, persons: Any, presence_reader: Any, preview_source: Any,
    proactive_runner: Any, quote_window: Any,
    reasoning_strip_store: Any, registry: Any, rosters: Any, runner: Any,
    shared: Any, slots: Any, tag_trace_store: Any, tool_call_log_store: Any,
    tool_registry: Any, ambient: AmbientEngagement | None = None,
) -> PathWiring:
    # Three occasions need a fire turn: a reminder coming due, a compute job
    # that has finished and needs delivering, and a participation decision.
    fire_path = _wire_fire_path(
        metrics,
        quote_window,
        reasoning_strip_store,
        llm_state,
        access,
        allowlist,
        presence_reader,
        audit,
        computer_context,
        registry,
        limits,
        lineage,
        rosters,
        documents_context,
        doctrine_store,
        participation_runner,
        tag_trace_store,
        cfg,
        media_join,
        decision_log,
        clock,
        tool_registry,
        preview_source,
        shared,
        runner,
        persons,
        proactive_runner,
        tool_call_log_store, ambient=ambient,
    )
    _path_lost_jobs(
        metrics, background, lost_jobs, slots, allowlist, fire_path, access)
    return PathWiring(fire_path=fire_path)


def _fire_turn_args(
    metrics: Any, quote_window: Any, reasoning_strip_store: Any, llm_state: Any,
    presence_reader: Any, audit: Any,
    computer_context: Any, registry: Any, limits: Any, lineage: Any,
    rosters: Any, documents_context: Any,
    doctrine_store: Any, participation_runner: Any, tag_trace_store: Any, cfg: Any,
    media_join: Any, decision_log: Any, clock: Any, tool_registry: Any,
    preview_source: Any, shared: Any, runner: Any, persons: Any,
    proactive_runner: Any, tool_call_log_store: Any,
    access: Any = None,
) -> Any:
    """The collaborators a fire turn shares with the tag path — one of each."""
    return {
        "access": access,
        "tag_trace_store": tag_trace_store,
        "persons": persons,
        "records": audit,
        "lineage": lineage,
        "shared": shared,
        "self_ids": registry.self_aliases(),
        "media_join": media_join,
        # The shared quote-window resolver (DEC-195). The SAME instance `build_assembler` above
        # holds — a fire turn reads the same `context_window`-sized transcript a tag reply does,
        # and a reply INSIDE that window can still quote a parent outside it, whether or not…
        "quote_window": quote_window,
        "doctrine_store": doctrine_store,
        "metrics": metrics,
        "runner": runner,
        "adapters": dict(registry.adapters),
        "registry": tool_registry,
        "canary": cfg.doctrine.canary,
        "display_name": cfg.doctrine.display_name,
        "ai_peer": cfg.agent.name,
        "context_window": cfg.store.context_window,
        "limits": limits,
        "defer_tools": cfg.llm.defer_tools,
        # `[heartbeat]`, not `[llm]`: nobody is waiting on a fire turn, so
        # the 60s chosen for a person staring at a group chat is the wrong
        # bound.
        "timeout_seconds": cfg.heartbeat.timeout_seconds,
        "clock": clock,
        "rosters": rosters,
        # The SAME preview source the tag path holds. A fire turn is a
        # message into the same group, so a link in it earns the same card.
        "preview_source": preview_source,
        "llm_state": llm_state,
        "tool_call_log_store": tool_call_log_store,
        "reasoning_strip_store": reasoning_strip_store,
    }


def _fire_grounding_args(
    allowlist: Any, cfg: Any, clock: Any, computer_context: Any,
    decision_log: Any, documents_context: Any, presence_reader: Any,
) -> Any:
    """The read-side grounding a fire determination grounds on."""
    return {
        # The reminder-derived Event registry (DEC-139): kind -> factory, wired here at the
        # composition root so the domain type stays free of app wiring. The registry holds the
        # kinds whose Events are PRODUCED BY a due Reminder row; compute/relay/lost-job call…
        "event_registry": {
            # The proactive act turn: a row the Cognition session's `remind` writes, built
            # `person_id=None`. Registered unconditionally — a row of this kind can only exis…
            # writer was once wired, and an unregistered kind fails the row `failed_error` wi…
            "proactive": proactive_occasion,
        },
        "standing_store_timeout_seconds": cfg.standing.store_timeout_seconds,
        # The shared decision log, written from `_determined` — the one method all four
        # determination exits already converge on. Participation and proactive act turns only; a
        # reminder firing is not a decision about whether to speak.
        "decisions": decision_log,
        # `<presence>` — the SAME reader the tag path's assembler holds, so a participation turn
        # or a reminder knows where it is the way a tag does. `<computer>`, the reader the tag
        # path's assembler holds; `None` while `[computer]` is off.
        "computer": computer_context,
        "documents": documents_context,
        "presence": presence_reader,
        "policy": allowlist,
    }


def _fire_occasion_args(cfg: Any, participation_runner: Any, proactive_runner: Any) -> Any:

    """The runners and shadow-review channels only certain fire occasions use."""
    return {
        # The participation occasion's own runner — None whenever the
        # occasion is disabled, which is also exactly when no participation
        # Event can reach `speak` (no policy marks one, no trigger exists).
        "participation_runner": participation_runner,
        # The proactive act turn's runner: the same auto-runner, under its own name. Gated on a
        # HOME ROOM existing: a row written yesterday still comes due; the screen below admits it,…
        "proactive_runner": proactive_runner,
        # The shadow mirror: wired only when the operator turned BOTH the occasion AND the
        # review surface on — a mirrored determination always cleared the room opt-in and the
        # enabled gate first. The channel id is validated non-empty by `ParticipationConfig`…
        "shadow_channel": (
            cfg.participation.shadow_channel
            if cfg.participation.enabled and cfg.participation.shadow
            else None
        ),
        "shadow_platform": cfg.participation.shadow_platform,
    }


def _wire_fire_path(
    metrics: Any, quote_window: Any, reasoning_strip_store: Any, llm_state: Any,
    access: Any, allowlist: Any, presence_reader: Any, audit: Any,
    computer_context: Any, registry: Any, limits: Any,
    lineage: Any, rosters: Any, documents_context: Any,
    doctrine_store: Any, participation_runner: Any, tag_trace_store: Any,
    cfg: Any, media_join: Any, decision_log: Any, clock: Any,
    tool_registry: Any, preview_source: Any, shared: Any, runner: Any,
    persons: Any, proactive_runner: Any,
    tool_call_log_store: Any, ambient: AmbientEngagement | None = None,
) -> Any:
    """The real fire turn, built only when some occasion can fire one."""
    if not (
        cfg.compute.enabled or cfg.participation.enabled
    ):
        return None
    shared_kwargs = {
        "metrics": metrics,
        "quote_window": quote_window,
        "reasoning_strip_store": reasoning_strip_store,
        "llm_state": llm_state,
        "presence_reader": presence_reader,
        "audit": audit,
        "computer_context": computer_context,
        "registry": registry,
        "limits": limits,
        "lineage": lineage,
        "rosters": rosters,
        "documents_context": documents_context,
        "doctrine_store": doctrine_store,
        "participation_runner": participation_runner,
        "tag_trace_store": tag_trace_store,
        "cfg": cfg,
        "media_join": media_join,
        "decision_log": decision_log,
        "clock": clock,
        "tool_registry": tool_registry,
        "preview_source": preview_source,
        "shared": shared,
        "runner": runner,
        "persons": persons,
        "proactive_runner": proactive_runner,
        "tool_call_log_store": tool_call_log_store,
        "access": access,
    }
    return FirePath(
        ambient=ambient,
        **_fire_turn_args(**shared_kwargs),
        **_fire_grounding_args(
            allowlist=allowlist,
            cfg=cfg,
            clock=clock,
            computer_context=computer_context,
            decision_log=decision_log,
            documents_context=documents_context,
            presence_reader=presence_reader,
        ),
        **_fire_occasion_args(
            cfg=cfg,
            participation_runner=participation_runner,
            proactive_runner=proactive_runner,
        ),
    )


def _path_lost_jobs(
    metrics: Any, background: Any, lost_jobs: Any, slots: Any,
    allowlist: Any, fire_path: Any, access: Any,
) -> Any:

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
            "%d compute job(s) lost across the restart and NOBODY CAN BE TOLD — "
            "this deployment wires no fire path (participation and "
            "compute both off)",
            len(lost_jobs),
        )
    return PathWiring(fire_path=fire_path)


@dataclass(frozen=True)
class ComputePollerWiring:
    pass


def compute_poller(
    allowlist: Any, background: Any, blobs: Any, cfg: Any,
    clock: Any, compute_backends: Any, compute_jobs: Any, document_service: Any,
    fire_path: Any, media_objects: Any, metrics: Any, slots: Any,
    access: Any = None, persons: Any = None,
) -> ComputePollerWiring:

    # The compute-job poller: a background loop, gated on BOTH the feature flag and a live
    # `fire_path` (a compute job is delivered as a fire turn into the same conversation,
    # exactly as a reminder is). `compute_backends` is only non-empty when…
    if cfg.compute.enabled and fire_path is not None and compute_backends:
        compute_poller = ComputeJobPoller(
            store=compute_jobs,
            backends=compute_backends,
            documents=document_service if cfg.documents.enabled else None,
            # A finished clip's bytes are kept where a generated image's are (DEC-138): the
            # same blob store and media index, so `media_search` / `media_send` reach it.
            blobs=blobs,
            media=media_objects,
            # `speak`, NOT `run`: `run` is the heartbeat's reminder-shaped
            # adapter and would need rows this occasion does not have.
            speak=fire_path.speak,
            # The SAME `slots` every other path into a conversation holds.
            # Two would be two locks and no serialisation at all.
            slots=slots,
            metrics=metrics,
            tick_seconds=cfg.compute.poll_tick_seconds,
            clock=clock,
            policy=allowlist,
            access=access,
            persons=persons,
        )
        background.spawn(compute_poller.run())
    return ComputePollerWiring()
