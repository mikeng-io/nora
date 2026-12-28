"""Progress reactions on the tagging message.

An authored reaction is delivered by Deliverer, not by this stage. Its observer
clears progress before that action and suppresses later progress replacement.
The per-indicator lock serializes that handover with already scheduled resolution.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.ports import EngagementRequest, ReactionResult

log = logging.getLogger("nora.engagement.indicate")

ACK = "\N{EYES}"                       # 👀 — accepted, working
DONE = "\N{WHITE HEAVY CHECK MARK}"    # ✅ — replied
#: How long the end of a turn waits for its marks.
MARK_SECONDS = 5.0
GAVE_UP = "\N{WARNING SIGN}\N{VARIATION SELECTOR-16}"  # ⚠️ — finished with nothing to say


@dataclass
class Indicator:
    """One tag's reaction lifecycle. Per-tag state lives here and dies with the
    tag — never on the adapter, which outlives every tag and would accumulate
    one entry per conversation forever (the `Handler._prefills` leak shape)."""

    adapter: Any
    target: ConversationTarget
    author: str
    timestamp: int
    tag_id: str
    metrics: Any
    # Signal leaves the platform handle empty because it addresses reactions by author and
    # timestamp.
    message_id: str = ""
    placed: asyncio.Event = field(default_factory=asyncio.Event)
    # First resolution wins because delivery and pipeline cleanup can both settle the indicator.
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    # Its last mark was asked of the platform, whatever became of it.
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    reaction_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    authored_reaction: bool = False
    reaction_confirmed: bool = False
    # The turn ran before, so its mark is asked of the platform's ledger alone, which repeats it
    # without a second effect and keeps the numbers of the acts after it.
    again: bool = False
    delivery_acts: Any = None
    ordinal: int = 0
    # Its acts are named by what they do, so that an end that was cut off can be made again.
    ends: bool = False


async def _react(indicator: Indicator, emoji: str, *, phase: str, remove: bool = False) -> None:
    """Count failures without letting optional reaction errors affect the turn."""
    # getattr, not an isinstance on the port: an adapter without react is counted and skipped.
    react: Callable[..., Awaitable[ReactionResult]] | None = getattr(
        indicator.adapter, "react", None,
    )
    platform = indicator.target.platform
    if react is None:
        indicator.metrics.inc(
            "nora_reactions_total", platform=platform, phase=phase, status="unsupported",
        )
        return
    try:
        async def call() -> ReactionResult:
            return await react(
                target=indicator.target, emoji=emoji, to_author=indicator.author,
                to_timestamp=indicator.timestamp, to_message_id=indicator.message_id,
                remove=remove,
            )

        ordinal = indicator.ordinal
        indicator.ordinal += 1
        acts = None if indicator.again and phase == "ack" else indicator.delivery_acts
        result = await call() if acts is None else await acts.run(
            "platform.progress", indicator.target, indicator.tag_id, ordinal, call,
            author=indicator.author, from_pass=False,
            identity_key=f"{indicator.tag_id}:{phase}" if indicator.ends else None,
        )
        status = (
            "sent" if result is not None and result.ok
            else "unsupported" if result is not None and not result.supported
            else "failed"
        )
    except Exception:
        # Keep decoration failures visible to operators without interrupting the reply.
        log.warning("reaction %s failed (tag=%s)", phase, indicator.tag_id, exc_info=True)
        status = "failed"
    indicator.metrics.inc(
        "nora_reactions_total", platform=platform, phase=phase, status=status,
    )


async def _place(indicator: Indicator) -> None:
    try:
        await _react(indicator, ACK, phase="ack")
    finally:
        # Release the event in finally so cancellation cannot strand the resolver.
        indicator.placed.set()


async def _resolve(indicator: Indicator, *, delivered: bool) -> None:
    try:
        await _replace(indicator, delivered=delivered)
    finally:
        indicator.closed.set()


async def _replace(indicator: Indicator, *, delivered: bool) -> None:
    async with indicator.reaction_lock:
        if indicator.authored_reaction:
            if not indicator.reaction_confirmed:
                indicator.settled.clear()
            return
        with contextlib.suppress(Exception):
            await indicator.placed.wait()
        # Retract first because implicit replacement is unverified and two simultaneous indicators
        # would contradict each other.
        await _react(indicator, ACK, phase="clear", remove=True)
        await _react(
            indicator, DONE if delivered else GAVE_UP,
            phase="done" if delivered else "gave_up",
        )


async def take_back(indicator: Indicator | None) -> None:
    """Retract the progress mark and leave no other: the sender may not be answered. Awaited,
    because a turn whose work has ended may act no more."""
    if indicator is None or indicator.settled.is_set():
        return
    indicator.settled.set()

    async def clear() -> None:
        async with indicator.reaction_lock:
            await indicator.placed.wait()
            await _react(indicator, ACK, phase="clear", remove=True)

    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(clear(), MARK_SECONDS)
    indicator.closed.set()


async def quiet(indicator: Indicator | None) -> None:
    """Until no mark of the run is under way: once its turn has ended, none may be put."""
    if indicator is None:
        return
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(MARK_SECONDS):
            await indicator.placed.wait()
            if indicator.settled.is_set() and not indicator.authored_reaction:
                await indicator.closed.wait()


async def end(
    adapter: Any, request: EngagementRequest, metrics: Any, acts: Any, *,
    clear: bool, gave_up: bool,
) -> None:
    """Take the progress mark from a turn that ends, and say that nothing comes if it does not."""
    message = request.message
    indicator = Indicator(
        adapter=adapter, target=message.target(), author=message.sender_id,
        timestamp=message.timestamp, message_id=message.message_id, tag_id=request.tag_id,
        metrics=metrics, delivery_acts=acts, ends=True)
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(MARK_SECONDS):
            if clear:
                await _react(indicator, ACK, phase="clear", remove=True)
            if gave_up:
                await _react(indicator, GAVE_UP, phase="gave_up")


def begin(
    *,
    adapter: Any,
    message: NormalizedMessage,
    tag_id: str,
    metrics: Any,
    spawn: Callable[[Coroutine[Any, Any, None]], Any],
    delivery_acts: Any = None,
    again: bool = False,
) -> Indicator | None:
    """Return None without a sender or timestamp to target, and for a sentence said in a voice
    room, which nobody can react to. Signal accepts a phone number or bare ACI, so a sender who
    hides their number can still receive a reaction."""
    if message.voice or not message.sender_id or not message.timestamp:
        log.debug("no reaction target for tag=%s; skipping the indicator", tag_id)
        return None
    indicator = Indicator(
        adapter=adapter, target=message.target(), author=message.sender_id,
        timestamp=message.timestamp, tag_id=tag_id, metrics=metrics,
        message_id=message.message_id,
        delivery_acts=delivery_acts, again=again,
    )
    spawn(_place(indicator))
    return indicator


def resolve(
    *,
    indicator: Indicator | None,
    delivered: bool,
    spawn: Callable[[Coroutine[Any, Any, None]], Any],
) -> None:
    """Resolve once on delivery or cleanup so both paths can safely replace the pending reaction.
    First call wins: a delivery a later fault cannot undo keeps its success mark."""
    if indicator is None or indicator.settled.is_set():
        return
    # Spawn before latching because a failed spawn must leave cleanup free to retry.
    spawn(_resolve(indicator, delivered=delivered))
    indicator.settled.set()


class DeliverySettler:
    """Settle the visible indicator when delivery succeeds without waiting for loop completion."""

    def __init__(
        self,
        *,
        indicator: Indicator | None,
        spawn: Callable[[Coroutine[Any, Any, None]], Any],
    ) -> None:
        self._indicator = indicator
        self._spawn = spawn

    async def prepare_reaction(self) -> None:
        if self._indicator is None:
            return
        self._indicator.authored_reaction = True
        async with self._indicator.reaction_lock:
            await self._indicator.placed.wait()
            await _react(self._indicator, ACK, phase="clear", remove=True)

    def finish_reaction(self, *, ok: bool) -> None:
        if self._indicator is None:
            return
        self._indicator.reaction_confirmed = ok
        if ok:
            self._indicator.settled.set()
        else:
            self._indicator.authored_reaction = False

    def settle(self) -> None:
        """Mark only the first successful delivery. Contain indicator failures because the platform
        has already sent the message and an exception would misreport it."""
        try:
            resolve(indicator=self._indicator, delivered=True, spawn=self._spawn)
        except Exception:
            log.warning(
                "settling the indicator failed (tag=%s); the reply was DELIVERED "
                "and the pipeline's finally will still resolve it",
                self._indicator.tag_id if self._indicator else "-", exc_info=True,
            )
