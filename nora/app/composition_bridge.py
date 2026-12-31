"""Bridge runtime wiring step."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nora.agent import no_model
from nora.app.bridge_queue import BridgeRuntime, WorkRunner
from nora.app.portal_turns import PortalTurns
from nora.app.quiet_look import QuietLooks
from nora.domain.engagement import QUIET_LOOK
from nora.domain.lineage import PORTAL
from nora.infra.sql.bridge_store import WORK_KINDS, SqlBridgeStore
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.infra.sql.work_nudges import nudges_of
from nora.platform.bridge.inspection import QueueInspector
from nora.platform.bridge.inspection import prime as prime_queue_metrics
from nora.platform.bridged import bridge_platforms
from nora.platform.portal import PortalSurface


@dataclass(frozen=True)
class RuntimeWiring:
    bridge_runtime: Any


async def runtime(
    allowlist: Any, cfg: Any, engagement: Any, engine: Any,
    ingest: Any, metrics: Any,
    observation_store: Any, onboarding: Any,
    persons: Any, registry: Any, slots: Any,
    access: Any = None, room_command: Any = None, owner: Any = None, record_store: Any = None,
    hold_files: Any = None, loops: bool = True,
) -> RuntimeWiring:
    # Bridged platforms post inbound events to `POST /v1/intake/operations` into Postgres.
    bridged = bridge_platforms(cfg.platforms)
    bridge_store = SqlBridgeStore(engine)
    live = registry.live_platforms if bridged else frozenset
    # With no bridged platform the runner still runs, with no inspector: the portal needs
    # no bridge, and its owed turns are this runner's rows.
    bridge_runner = WorkRunner(
        store=bridge_store,
        ingest=ingest,
        engagement=engagement,
        slots=slots,
        adapters={**registry.adapters, PORTAL: PortalSurface(
            hold_files=hold_files, record_step=bridge_store.record_step)},
        # Claims only rows of LIVE platforms: a degraded platform's work
        # stays pending until its identity is registered. The portal is always live.
        live_platforms=lambda: live() | {PORTAL},
        portal=PortalTurns(access=access, policy=allowlist, lines=SqlTranscriptHistory(engine),
                           acts=getattr(record_store, "delivery_acts", None),
                           has_model=cfg.endpoint("tag")[0] != no_model.ADDRESS),
        metrics=metrics,
        # Absorption is a PER-MESSAGE admission fact, never a wiring constant: each obligation
        # carries the value canonical policy computed at ingest, and the deferred executor
        # rechecks the allowlist as it stands when the work actually runs.
        lease_seconds=cfg.bridges.lease_seconds,
        allowlist=allowlist,
        persons=persons,
        access=access,
        observations=observation_store,
        # The SAME predicate the live dispatcher holds — one command rule.
        room_command=room_command,
        onboarding=onboarding,
        nudges=nudges_of(engine),
        looks=(QuietLooks(engine, record_store, allowlist, cfg.engagement.queue.quiet_seconds)
               if cfg.engagement.queue.look_when_quiet else None),
    )
    bridge_runtime = BridgeRuntime(
        store=bridge_store,
        runner=bridge_runner,
        accounts={p: getattr(cfg.platforms, p).account_key for p in bridged},
        inspector=(QueueInspector(engine=engine, metrics=metrics)
                   if bridged and loops else None),
    )
    if owner is not None:
        owner.own_bridge(stop=bridge_runtime.stop)
    if bridged:
        # Zero-series for the counters the runtime increments — the REAL
        # work-kind and action-op tuples, so `increase()` over a series the
        # first event creates does not lose it.
        prime_queue_metrics(metrics, bridged, work_kinds=sorted(
            WORK_KINDS if bridge_runtime.runner._looks else WORK_KINDS - {QUIET_LOOK}))
    return RuntimeWiring(bridge_runtime=bridge_runtime)
