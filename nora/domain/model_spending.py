"""The month's spending on model calls, held under the installation's limit. Each attempt first
adds its largest possible cost; the answer's own usage then replaces it. An attempt that never
reports stays at the largest, so a killed call is never free.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol

from nora.domain.run_budget import RunBudgetError

log = logging.getLogger("nora.model_spending")

#: How long a call may wait for the count, in seconds. A room's slot is held meanwhile.
COUNT_TIMEOUT_SECONDS = 5.0
#: Why a call was refused, as the metric labels it.
REFUSALS = ("limit", "background_share", "unpriced", "unbounded", "count_unavailable")

_BACKGROUND: ContextVar[bool] = ContextVar("nora_background_work", default=False)


@contextmanager
def background_work(background: bool = True) -> Generator[None]:
    """Model calls inside are nobody's conversation, so they stop at the limit's earlier share."""
    token = _BACKGROUND.set(background)
    try:
        yield
    finally:
        _BACKGROUND.reset(token)


def in_background() -> bool:
    return _BACKGROUND.get()


class SpendingRefusedError(RunBudgetError):
    """A model call the month's limit refused. Terminal like a spent run budget: never retried."""


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """US dollars for one million tokens."""

    input: Decimal
    cached_input: Decimal
    output: Decimal

    @property
    def free(self) -> bool:
        return not (self.input or self.cached_input or self.output)

    def cost(self, *, input_tokens: int, cached_tokens: int, output_tokens: int) -> Decimal:
        """`input_tokens` includes the cached ones."""
        return ((input_tokens - cached_tokens) * self.input + cached_tokens * self.cached_input
                + output_tokens * self.output) / 1_000_000

    def largest(self, *, input_bytes: int, output_ceiling: int) -> Decimal:
        """No answer costs more: a token is never less than a byte."""
        return (input_bytes * max(self.input, self.cached_input)
                + output_ceiling * self.output) / 1_000_000


@dataclass(frozen=True, slots=True)
class Held:
    """What one attempt added to its month, until its answer replaces it."""

    month: date
    usd: Decimal
    price: ModelPrice


class SpendingCount(Protocol):
    """The month's one shared sum."""

    async def hold_cost(self, month: date, usd: Decimal, *, within: Decimal) -> Decimal | None:
        """Add `usd` and answer the new sum, or None when it would pass `within`."""
        ...

    async def settle_cost(self, month: date, *, held: Decimal, usd: Decimal) -> Decimal | None: ...


class _Metrics(Protocol):
    def inc(self, name: str, value: float = 1.0, **labels: object) -> None: ...
    def gauge(self, name: str, value: float, **labels: object) -> None: ...


class ModelSpending:
    """Asked by every gate a model call passes, once per attempt and before it leaves."""

    def __init__(
        self, count: SpendingCount, *, limit: Decimal, background_share: Decimal,
        prices: Mapping[str, ModelPrice], metrics: _Metrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._count = count
        self._limit = limit
        self._background_limit = limit * background_share
        self._prices = dict(prices)
        self._metrics = metrics
        self._clock = clock
        self._told: set[tuple[date, str]] = set()

    async def admit(
        self, *, model: Any, input_bytes: int, output_ceiling: int | None,
    ) -> Held | None:
        """Hold the attempt's largest cost, or refuse it. None means the model is free."""
        price = self._prices.get(model)
        if price is None:
            raise self._refuse("unpriced", f"model {model!r} has no price")
        if price.free:
            return None
        if output_ceiling is None:
            raise self._refuse("unbounded", "the request declares no output ceiling")
        month = self._clock().astimezone(UTC).date().replace(day=1)
        background = in_background()
        within = self._background_limit if background else self._limit
        held = Held(month, price.largest(
            input_bytes=input_bytes, output_ceiling=output_ceiling), price)
        try:
            async with asyncio.timeout(COUNT_TIMEOUT_SECONDS):
                total = await self._count.hold_cost(month, held.usd, within=within)
        except Exception as exc:
            raise self._refuse(
                "count_unavailable", f"the count could not be reached ({type(exc).__name__})",
            ) from exc
        if total is None:
            self._tell(month, "background" if background else "limit")
            raise self._refuse(
                "background_share" if background else "limit",
                f"${held.usd:.4f} more would pass ${within:.2f} for {month:%Y-%m}")
        self._measure(month, total)
        return held

    async def settle(
        self, held: Held, *, input_tokens: Any, output_tokens: Any, cached_tokens: Any = 0,
    ) -> None:
        """Replace the held cost by the real one. Unreadable usage leaves it held; never raises."""
        counts = (input_tokens, output_tokens, cached_tokens)
        if any(type(value) is not int or value < 0 for value in counts):
            return
        usd = held.price.cost(
            input_tokens=input_tokens, cached_tokens=min(cached_tokens, input_tokens),
            output_tokens=output_tokens)
        try:
            async with asyncio.timeout(COUNT_TIMEOUT_SECONDS):
                total = await self._count.settle_cost(held.month, held=held.usd, usd=usd)
        except Exception as exc:  # noqa: BLE001 — the answer is here; its cost stays held
            log.warning("model spending: a call stays at its largest cost (%s)",
                        type(exc).__name__)
            return
        if total is not None:
            self._measure(held.month, total)

    async def give_back(self, held: Held) -> None:
        """For an attempt no model ran: the provider turned it away, or was never reached."""
        await self.settle(held, input_tokens=0, output_tokens=0)

    def _refuse(self, reason: str, detail: str) -> SpendingRefusedError:
        self._metrics.inc("nora_model_calls_refused_total", reason=reason)
        return SpendingRefusedError(f"model spending: {detail}")

    def _measure(self, month: date, total: Decimal) -> None:
        self._metrics.gauge("nora_model_spending_limit_ratio", float(total / self._limit))
        if total >= self._background_limit:
            self._tell(month, "background")

    def _tell(self, month: date, mark: str) -> None:
        """One line per month and mark from this process, however many calls follow."""
        if (month, mark) in self._told:
            return
        self._told.add((month, mark))
        if mark == "limit":
            log.error("model spending: the limit of $%.2f for %s is reached; no paid model call "
                      "starts until the next month or a higher limit",
                      self._limit, f"{month:%Y-%m}")
        else:
            log.warning("model spending: $%.2f of the limit of $%.2f for %s is reached; background "
                        "work stops, conversation goes on",
                        self._background_limit, self._limit, f"{month:%Y-%m}")
