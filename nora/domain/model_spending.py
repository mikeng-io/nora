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
#: A refusal is logged again only after this share of the limit was counted since.
_TOLD_STEP = Decimal("0.01")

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


def no_model_ran(status: int) -> bool:
    """Whether a provider's answer refused the request itself. A 408 or 424 tells of a model that
    was already running, so it may be billed like any failed answer."""
    return 400 <= status < 500 and status not in (408, 424)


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

    async def hold_cost(
        self, month: date, usd: Decimal, *, within: Decimal,
    ) -> tuple[bool, Decimal]:
        """Add `usd` unless the sum would pass `within`; whether it was added, and the sum."""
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
        self._told: dict[tuple[date, str], Decimal] = {}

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
        reason = "background_share" if background else "limit"
        within = self._background_limit if background else self._limit
        held = Held(month, price.largest(
            input_bytes=input_bytes, output_ceiling=output_ceiling), price)
        try:
            async with asyncio.timeout(COUNT_TIMEOUT_SECONDS):
                added, total = await self._count.hold_cost(month, held.usd, within=within)
        except Exception as exc:
            raise self._refuse(
                "count_unavailable", f"the count could not be reached ({type(exc).__name__})",
            ) from exc
        self._metrics.gauge("nora_model_spending_limit_ratio", float(total / self._limit))
        if not added:
            detail = (f"${held.usd:.4f} more would pass ${within:.2f} for {month:%Y-%m}, with "
                      f"${total:.4f} counted")
            # A retry says nothing new, a fuller month does.
            told = self._told.get((month, reason))
            if told is None or total >= told + self._limit * _TOLD_STEP:
                self._told[month, reason] = total
                log.log(logging.WARNING if background else logging.ERROR,
                        "model spending: a %s call was refused: its largest cost of %s",
                        "background" if background else "conversation", detail)
            raise self._refuse(reason, detail)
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
        if total is None:
            return
        self._metrics.gauge("nora_model_spending_limit_ratio", float(total / self._limit))
        if total >= self._background_limit and (held.month, "share") not in self._told:
            self._told[held.month, "share"] = total
            log.warning("model spending: $%.2f of the limit of $%.2f for %s is counted; background "
                        "calls stop at $%.2f, conversation goes on",
                        total, self._limit, f"{held.month:%Y-%m}", self._background_limit)

    async def give_back(self, held: Held) -> None:
        """For an attempt no model ran: the provider turned it away, or was never reached."""
        await self.settle(held, input_tokens=0, output_tokens=0)

    def _refuse(self, reason: str, detail: str) -> SpendingRefusedError:
        self._metrics.inc("nora_model_calls_refused_total", reason=reason)
        return SpendingRefusedError(f"model spending: {detail}")
