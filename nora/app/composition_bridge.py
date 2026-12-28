from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import Any

import redis.asyncio as aioredis

from nora.agent import no_model
from nora.app.bridge_queue import BridgeRuntime, StreamReader, WorkRunner
from nora.app.portal_turns import PortalTurns
from nora.domain.lineage import PORTAL
from nora.infra.sql.bridge_store import WORK_KINDS, SqlBridgeStore
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.infra.sql.work_nudges import nudges_of
from nora.platform.bridge.inspection import QueueInspector
from nora.platform.bridge.inspection import prime as prime_queue_metrics
from nora.platform.bridged import bridge_platforms
from nora.platform.portal import PortalSurface

"""Bridge runtime wiring step."""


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

    # ---- platform bridges (docs/design/platform/README.md) ------------------------- Any platform
    # with `mode = "bridge"` consumes inbound over Redis Streams instead of its live
    # listener, and its adapter is a BridgeAdapter client of that bridge's action API. The…
    bridged = bridge_platforms(cfg.platforms)
    bridge_store = SqlBridgeStore(engine)
    bridge_redis: aioredis.Redis | None = None
    if bridged and loops:
        # Present by construction: `composition_platforms.adapters` refused
        # startup before the registry was built if it was not.
        bridge_redis = aioredis.from_url(
            cfg.credentials.get(cfg.bridges.redis_url_env, ""))
        if owner is not None:
            # Owned before the runtime pieces below can fail — the client
            # exists from here on.
            owner.own_bridge(redis=bridge_redis)
    live = registry.live_platforms if bridged else frozenset
    # With no bridged platform the runner still runs, with no Redis, no reader and no
    # inspector: the portal needs no bridge, and its owed turns are this runner's rows.
    bridge_runner = WorkRunner(
        store=bridge_store,
        redis=bridge_redis,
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

        onboarding=onboarding, nudges=nudges_of(engine),
    )
    bridge_runtime = BridgeRuntime(
        redis=bridge_redis,
        store=bridge_store,
        readers=[
            StreamReader(
                platform=p,
                account_key=getattr(cfg.platforms, p).account_key,
                redis=bridge_redis,
                store=bridge_store,
                metrics=metrics,
                # The first stream call waits for the platform to be live.
                wait_live=functools.partial(registry.wait_live, p),
            )
            for p in bridged if bridge_redis is not None
        ],
        runner=bridge_runner,
        # The inspector reads the REAL redis client + engine the runtime
        # runs on — a second connection would measure a different world.
        inspector=(QueueInspector(bridge_redis, engine=engine, metrics=metrics)
                   if bridge_redis is not None else None),
    )
    if owner is not None:
        owner.own_bridge(redis=bridge_runtime.redis, stop=bridge_runtime.stop)
    if bridged:
        # Zero-series for the counters the runtime increments — the REAL
        # work-kind and action-op tuples, so `increase()` over a series the
        # first event creates does not lose it.
        prime_queue_metrics(metrics, bridged, work_kinds=sorted(WORK_KINDS))
    return RuntimeWiring(bridge_runtime=bridge_runtime)
