"""Keep what each call of a model took: a measurement is noted at once and written beside the work,
so a database that is slow or away costs the row and never the call."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.audit_log import start_audit_log
from nora.app.runtime import BackgroundTasks
from nora.domain.audit_log import Place, Usage, happened
from nora.domain.usage import MODEL_CALL_KIND, ModelCall, keep_usage, usage_unit
from nora.infra.list_prices import Price, list_prices
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.usage import CallRow, SqlUsage
from nora.memory import active_act_authority, pass_woken_by
from nora.obs.metrics import Metrics
from nora.obs.tracing import attached

log = logging.getLogger("nora.app.usage")

#: How a lost row is counted, one by one.
_STAGE = "usage_record"
_WAITING = 1000
_WRITE_SECONDS = 10.0
#: The log's words for why a call failed.
_WHY = {"restarted": "restart", "provider_error": "provider", "provider_timeout": "timeout",
        "rate_limited": "rate_limited", "error": "error"}


class _Store(Protocol):
    async def add_calls(self, rows: Sequence[CallRow]) -> None: ...

    async def prune_all(self) -> int: ...

    async def add_listed(self, prices: Iterable[Price]) -> int: ...


def whose() -> tuple[str | None, str | None, str | None]:
    """The unit and the pass a call is made for, and what woke her for it. A private room's
    belongs to none, and so does one whose room cannot be told."""
    authority = active_act_authority()
    if authority is None:
        return usage_unit() or None, None, None
    context = authority.pass_context
    if context is None or context.room_is_dm:
        return None, None, None
    return context.unit, context.pass_id, context.occasion


def log_call(call: ModelCall, unit: str | None) -> None:
    """Enter a call in the audit log, as a part of what goes on around it."""
    traced = call.trace_id is not None and call.span_id is not None
    happened(
        MODEL_CALL_KIND, Place(unit, private=unit is None),
        status="success" if call.outcome == "ok" else "failure",
        reason="timeout" if call.outcome == "timeout" else _WHY.get(call.error_type or ""),
        usage=Usage(call.job, call.model, call.served_model, input_tokens=call.input_tokens,
                    cached_tokens=call.cached_tokens, output_tokens=call.output_tokens),
        began=call.at, duration_ms=call.duration_ms,
        trace=(call.trace_id or "", call.span_id or "") if traced else None)


class UsageRecord:
    """Takes measurements and writes them, those that came meanwhile together."""

    def __init__(
        self, store: _Store, metrics: Metrics, *,
        spawn: Callable[[Coroutine[Any, Any, None]], object],
    ) -> None:
        self._store, self._metrics, self._spawn = store, metrics, spawn
        self._rows: list[CallRow] = []
        self._writing = False
        self._one_at_a_time = asyncio.Lock()

    async def prune_all(self) -> int:
        return await self._store.prune_all()

    async def add_list_prices(self) -> None:
        """Hold the list prices of this release, where they are not those held already."""
        await self._store.add_listed(list_prices())

    async def close(self) -> None:
        """Write what still waits, once the tasks that would have written it are gone."""
        await self._write()

    def __call__(self, call: ModelCall) -> None:
        """Note one call. Never raises and never waits."""
        try:
            unit, pass_id, occasion = whose()
            log_call(call, unit)
            if len(self._rows) >= _WAITING:
                self._metrics.inc("nora_errors_total", stage=_STAGE)
                return
            self._rows.append(CallRow(
                call, unit, pass_id, occasion, None if pass_id is None else pass_woken_by()))
            if not self._writing:
                writing = self._write()
                try:
                    self._spawn(writing)
                except BaseException:
                    writing.close()
                    raise
                self._writing = True
        except Exception as exc:  # noqa: BLE001 — a call is never lost for its record
            log.error("a model call was not recorded: %s", type(exc).__name__)
            self._lose(self._rows)

    def _lose(self, rows: list[CallRow]) -> None:
        self._metrics.inc("nora_errors_total", len(rows), stage=_STAGE)
        rows.clear()

    async def _write(self) -> None:
        rows: list[CallRow] = []
        try:
            # Not part of the trace whose call happened to be noted first.
            with attached(None):
                async with self._one_at_a_time:
                    while self._rows:
                        rows, self._rows = self._rows, []
                        try:
                            async with asyncio.timeout(_WRITE_SECONDS):
                                await self._store.add_calls(rows)
                            rows = []
                        except Exception as exc:  # noqa: BLE001 — its text may quote a row
                            log.error("model calls were not recorded: %s", type(exc).__name__)
                            self._lose(rows)
        finally:
            self._writing = False
            if rows:  # stopped in the middle of it
                self._lose(rows)


async def add_list_prices(record: UsageRecord, metrics: Metrics) -> None:
    """The same for a start, which goes on without them: costs are then told at older prices."""
    try:
        await record.add_list_prices()
    except Exception as exc:  # noqa: BLE001 — a start never waits for a price
        log.error("the list prices were not added: %s", type(exc).__name__)
        metrics.inc("nora_errors_total", stage="list_prices")


def start_usage(
    engine: AsyncEngine, metrics: Metrics, spawn: Callable[[Coroutine[Any, Any, None]], object],
) -> UsageRecord:
    """Keep every call that this process makes from now on, and give back the record."""
    record = UsageRecord(SqlUsage(engine), metrics, spawn=spawn)
    keep_usage(record)
    return record


@asynccontextmanager
async def operator_usage(url: str) -> AsyncIterator[None]:
    """Keep the calls a command makes, and wait at its end until they are written."""
    engine, background = create_sql_engine(url), BackgroundTasks()
    record = start_usage(engine, Metrics(), background.spawn)
    entries = start_audit_log(engine, Metrics(), background.spawn, service="nora-command")
    try:
        yield
    finally:
        await background.drain()
        await record.close()
        await entries.close()
        await engine.dispose()
