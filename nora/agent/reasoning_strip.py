"""Inspect the formatted Chat Completions request for lost reasoning. Observe without retrying
because a retry would disguise deterministic loss as intermittent."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from strands.hooks import (
    AfterModelCallEvent,
    BeforeModelCallEvent,
    HookProvider,
    HookRegistry,
)

from ..domain.reasoning_strip import ReasoningStripObservation
from ..obs.metrics import Metrics
from .punctuation import undash

log = logging.getLogger("nora.reasoning_strip")


def _utc_now() -> datetime:
    """Keep the default clock local to avoid importing the tool surface."""
    return datetime.now(UTC)


# Bound each insert to two seconds because the turn holds the room slot and SQL has no statement
# deadline.
DEFAULT_WRITE_TIMEOUT_SECONDS = 2.0

#: The content-block key the Chat Completions formatter refuses to carry.
#: One spelling, shared by the detector and the contract test that pins the
#: SDK's behaviour against it.
REASONING_BLOCK_KEY = "reasoningContent"

# Use the same reasoning key as the formatter because upstream silently discards reasoning_content.
CARRIED_REASONING_FIELD = "reasoning"


def reasoning_blocks(messages: Iterable[Any] | None) -> int:
    """Count blocks the transport drops. Treat unexpected SDK shapes as zero so counting cannot
    break the turn."""
    total = 0
    for message in messages or ():
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        total += sum(
            1 for block in content
            if isinstance(block, dict) and REASONING_BLOCK_KEY in block
        )
    return total


def reasoning_text(block: Any) -> str:
    """The readable text of one `reasoningContent` block; `""` for a redacted
    or unreadable one, which cannot be carried as text."""
    content = block.get(REASONING_BLOCK_KEY) if isinstance(block, dict) else None
    inner = content.get("reasoningText") if isinstance(content, dict) else None
    text = inner.get("text") if isinstance(inner, dict) else None
    return text if isinstance(text, str) else ""


def _formatted(format_request: Callable[..., Any], message: Any) -> list[Any]:
    """The messages one message is sent as."""
    from .telemetry import _REQUEST_PROBE
    token = _REQUEST_PROBE.set(True)
    try:
        request = format_request([message])
    finally:
        _REQUEST_PROBE.reset(token)
    return list(request.get("messages") or ())


def _carried_field(formatted: Iterable[Any]) -> str:
    """The reasoning text of a chat-completions message; empty means none goes out."""
    fields = [
        entry.get(CARRIED_REASONING_FIELD) for entry in formatted
        if isinstance(entry, dict) and entry.get("role") == "assistant"
    ]
    return fields[0] if len(fields) == 1 and isinstance(fields[0], str) else ""


def dropped_reasoning_blocks(model: Any, messages: Iterable[Any] | None) -> int:
    """Compare input blocks against each formatted message. Count all as dropped on formatter
    failure because undercounting would look like a successful repair."""
    messages = list(messages or ())
    blocks = reasoning_blocks(messages)
    if not blocks:
        return 0
    format_request = getattr(model, "format_request", None)
    if not callable(format_request):
        return blocks
    reached = 0
    try:
        for message in messages:
            if not reasoning_blocks([message]):
                continue
            formatted = _formatted(format_request, message)
            # Converse carries the block itself, so what is sent is counted directly.
            reached += reasoning_blocks(formatted)
            field = _carried_field(formatted)
            if not field:
                continue
            for block in message["content"]:
                text = reasoning_text(block)
                # `undash`: the dash-free model rewrites the request after
                # formatting, and the carried text is what she reads.
                if text and (text in field or undash(text) in field):
                    reached += 1
    except Exception:  # noqa: BLE001 — on the reply path, inside a hook
        log.warning("reasoning_strip: could not format the pending request")
        return blocks
    return max(blocks - reached, 0)


def _model_identity(agent: Any) -> tuple[str, str]:
    """Read the active provider instead of guessing from config. Empty fields mean unreadable."""
    model = getattr(agent, "model", None)
    get_config = getattr(model, "get_config", None)
    if not callable(get_config):
        return "", ""
    try:
        config = get_config() or {}
        params = config.get("params") or {}
        return str(config.get("model_id") or ""), str(params.get("reasoning_effort") or "")
    except Exception:  # noqa: BLE001 — provenance is not worth losing a turn over
        log.warning("reasoning_strip: could not read the model config")
        return "", ""


class ReasoningStripWatch(HookProvider):
    """Count lost reasoning per invocation. Register after the guard so cancelled requests do not
    count as strips. With no store, record metrics only."""

    def __init__(
        self,
        *,
        path: str,
        metrics: Metrics,
        tag_id: str | None = None,
        store: Any = None,
        clock: Callable[[], datetime] | None = None,
        write_timeout_seconds: float = DEFAULT_WRITE_TIMEOUT_SECONDS,
    ) -> None:
        self._path = path
        self._metrics = metrics
        self._tag_id = tag_id
        self._store = store
        self._clock = clock
        self._write_timeout_seconds = write_timeout_seconds
        # Calls that COMPLETED, not attempts (as in `ReplyGuard._after_model`):
        # `BeforeModelCallEvent` fires inside the retry loop, so an attempt that
        # raised is the same call re-entered, not the next one.
        self._model_calls = 0
        self._continuation_calls = 0
        self._strip_calls = 0
        self._stripped_blocks = 0
        self._model = ""
        self._reasoning_effort = ""
        # Message depth advances between real calls but stays fixed across retries.
        self._pending: tuple[int, int] | None = None
        self._last_depth = -1
        self._flushed = False

    # -- the two hooks ------------------------------------------------------

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(AfterModelCallEvent, self._after_model)

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        try:
            if event.cancel:
                # Another hook already refused this pass (see the class
                # docstring). Nothing will be formatted, so nothing is stripped.
                self._pending = None
                return
            agent = getattr(event, "agent", None)
            messages = getattr(agent, "messages", None) or []
            model, effort = _model_identity(agent)
            # Empty identity fields signal an unreadable provider and must never erase an earlier
            # reading.
            if model:
                self._model = model
            if effort:
                self._reasoning_effort = effort
            self._pending = (
                len(messages),
                dropped_reasoning_blocks(getattr(agent, "model", None), messages),
            )
        except Exception:
            log.exception("ReasoningStripWatch._before_model raised; ignoring")
            self._pending = None

    def _after_model(self, event: AfterModelCallEvent) -> None:
        """Settle successful calls only because the SDK can retry exceptions."""
        try:
            pending, self._pending = self._pending, None
            if pending is None:
                return
            if getattr(event, "exception", None) is not None:
                return
            depth, blocks = pending
            if depth <= self._last_depth:
                # The same position, asked twice. Counted once: the ratio is
                # strips per opportunity in the conversation, not per HTTP
                # request.
                return
            self._last_depth = depth
            is_continuation = self._model_calls > 0
            self._model_calls += 1
            if is_continuation:
                self._continuation_calls += 1
            if blocks:
                self._strip_calls += 1
                # Use the maximum because each growing request repeats earlier dropped blocks.
                self._stripped_blocks = max(self._stripped_blocks, blocks)
                if not is_continuation:
                    # Prefill contains no reasoning. Preserve impossible counts so flush rejects the
                    # row and exposes the inconsistency.
                    log.warning(
                        "reasoning_strip: the FIRST model call of a %s turn "
                        "already carried %d reasoning block(s) — the prefill, "
                        "not the loop, is the source", self._path, blocks,
                    )
            if is_continuation:
                self._metrics.inc(
                    "nora_reasoning_strip_total",
                    path=self._path,
                    outcome="stripped" if blocks else "clean",
                )
        except Exception:
            log.exception("ReasoningStripWatch._after_model raised; ignoring")

    # -- what the turn leaves behind ----------------------------------------

    @property
    def observation(self) -> ReasoningStripObservation | None:
        """Return no row without a continuation because there was no opportunity to lose
        reasoning."""
        if self._continuation_calls <= 0:
            return None
        now = self._clock() if self._clock is not None else _utc_now()
        return ReasoningStripObservation(
            id=uuid4(),
            path=self._path,
            model=self._model,
            reasoning_effort=self._reasoning_effort,
            tag_id=self._tag_id,
            model_calls=self._model_calls,
            continuation_calls=self._continuation_calls,
            strip_calls=self._strip_calls,
            stripped_blocks=self._stripped_blocks,
            created_at=now,
        )

    async def flush(self) -> None:
        """Write at most once within a deadline because the conversation slot remains held. Never
        let observation failure abort the turn."""
        if self._flushed:
            return
        self._flushed = True
        if self._store is None:
            return
        # No opportunity means no attempted write, so leave even failure counters unchanged.
        outcome: str | None = "failed"
        try:
            observation = self.observation
            if observation is None:
                outcome = None
                return
            if observation.strip_calls > observation.continuation_calls:
                # Cannot come from the loop. The table's CHECK would refuse it as
                # an `IntegrityError` indistinguishable from a database blip, so
                # it is refused here under its own name.
                log.error(
                    "reasoning_strip: refusing an impossible row (%s): "
                    "strip_calls=%d > continuation_calls=%d",
                    self._path, observation.strip_calls,
                    observation.continuation_calls,
                )
                outcome = "impossible"
                return
            await asyncio.wait_for(
                self._store.record_observation(observation),
                timeout=self._write_timeout_seconds,
            )
            outcome = "ok"
        except Exception:
            log.exception("ReasoningStripWatch write failed; ignoring")
        finally:
            try:
                if outcome is not None:
                    self._metrics.inc(
                        "nora_reasoning_strip_writes_total", outcome=outcome,
                    )
            except Exception:
                # The counter is the last thing that may take a turn down:
                # `Metrics.inc` raises `KeyError` on an undeclared name, and this
                # runs past the stage's own `except`.
                log.exception("ReasoningStripWatch could not record its outcome")
