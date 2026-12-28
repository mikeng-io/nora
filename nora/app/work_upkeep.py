"""The upkeep nobody records as work, one pass of each: what the loops of a Nora at home do at
their intervals, for one who runs without loops and is asked to sweep instead."""

from __future__ import annotations

import functools
import importlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from nora.app.link_notices import notice_sender
from nora.app.own_reach import say_where

log = logging.getLogger("nora.app.work_upkeep")


def keeps_horizons(cfg: Any) -> bool:
    """Whether these settings let anything recorded end by its age or number."""
    return bool(cfg.store.prune_enabled
                or cfg.memory.retention.horizon_days.keys() - {"fetched_pages"})


class Upkeep:
    """`run` makes each pass that these settings have a loop for. One that fails is told and
    counted as its loop does, and the next sweep tries it again."""

    def __init__(self, cfg: Any, deps: Any) -> None:
        self._cfg, self._deps, self._metrics = cfg, deps, deps.metrics
        stores = (deps.record_store if keeps_horizons(cfg) else None, deps.lapsed_files,
                  deps.drafts, deps.usage, deps.audit_log)
        self._passes: list[tuple[str, Callable[[], Awaitable[object]]]] = [
            ("prune", store.prune_all) for store in stores if store is not None]
        if deps.usage is not None:
            self._passes.append(("list_prices", deps.usage.add_list_prices))
        if cfg.identity.backend == "managed":
            self._passes += [
                ("reconcile", deps.managed_services.reconcile),
                ("link_notices", notice_sender(cfg, deps).send_owed),
                ("first_account_where", functools.partial(say_where, deps))]
            if cfg.identity.managed.sign_in_providers:
                self._passes.append(("provider_accounts", self._provide_accounts))
        # The one that can take long goes last; cut off, the next sweep goes on with it.
        self._passes.append(("prune", deps.dropped_history.prune_all))

    async def run(self) -> None:
        for stage, once in self._passes:
            try:
                await once()
            except Exception as exc:  # noqa: BLE001 — one never keeps the others from their turn
                log.error("upkeep failed: %s (%s)", stage, type(exc).__name__)
                self._metrics.inc("nora_errors_total", stage=stage)

    async def _provide_accounts(self) -> None:
        people = importlib.import_module("nora.people").wire
        await (await people.provider_accounts(
            self._deps.managed_services, cfg=self._cfg, session=self._deps.managed_session,
        )).provide()
