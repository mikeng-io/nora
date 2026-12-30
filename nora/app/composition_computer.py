"""The computer area's composition: stores, scoped runners and the
`<computer>` context block, lifted whole out of `build_dependencies`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import nora.computer as computer_area
from nora.domain.computer_vms import ScopedEndpoint


@dataclass(frozen=True)
class ComputerWiring:
    browser_manager: Any
    computer: Any
    computer_admission: Any
    computer_context: Any
    computer_events: Any
    computer_leases: Any
    computer_probe: Any
    computer_queue_runner: Any
    computer_scope_for: Any
    computer_sessions: Any
    computer_task_backend: Any


async def build_computer(
    *,
    allowlist: Any, background: Callable[[], Any], cfg: Any, clock: Any,
    compute_jobs: Any, computer_context: Callable[[], Any], engine: Any,
    metrics: Any, op_clock: Any, access: Any, owner: Any = None,
    eval_computer: ScopedEndpoint | None = None,
) -> ComputerWiring:
    """Build stores before scoped runtime and context. Defer forward references until use and
    register acquisitions as ownership grows."""
    wire = computer_area.wire
    stores = wire.stores(cfg=cfg, engine=engine, metrics=metrics)
    scoped = await wire.scoped(
        allowlist=allowlist, access=access,
        eval_computer=eval_computer,
        background=background,
        cfg=cfg,
        clock=clock,
        compute_jobs=compute_jobs,
        computer=stores.computer,
        computer_context=computer_context,
        computer_events=stores.computer_events,
        computer_metrics=stores.computer_metrics,
        computer_probe=stores.computer_probe,
        computer_token=stores.computer_token,
        engine=engine,
        metrics=metrics,
        op_clock=op_clock,
        owner=owner,
    )
    context = wire.context(
        allowlist=allowlist,
        browser_tabs=scoped.browser_tabs,
        cfg=cfg,
        computer=scoped.computer,
        computer_events=stores.computer_events,
        computer_scope_for=scoped.computer_scope_for,
        computer_sessions=stores.computer_sessions,
        computer_tasks=scoped.computer_tasks,
        engine=engine,
        metrics=metrics,
    )
    return ComputerWiring(
        browser_manager=scoped.browser_manager,
        computer=scoped.computer,
        computer_admission=scoped.computer_admission,
        computer_context=context.computer_context,
        computer_events=stores.computer_events,
        computer_leases=stores.computer_leases,
        computer_probe=scoped.computer_probe,
        computer_queue_runner=scoped.computer_queue_runner,
        computer_scope_for=scoped.computer_scope_for,
        computer_sessions=stores.computer_sessions,
        computer_task_backend=scoped.computer_task_backend,
    )
