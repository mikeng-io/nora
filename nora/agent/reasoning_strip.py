"""Detector for reasoning blocks the Chat Completions transport discards.

"""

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
    """The default clock.

    """
    return datetime.now(UTC)


#: How long ONE row's INSERT may take before it is abandoned.
#:
#: A slot-hold bound, not a tuning knob (same rule as
#: `nora.app.fire.FirePath.__init__`, `standing_store_timeout_seconds`): the
#: conversation's slot is held around the whole turn, `create_sql_engine` sets
#: no `command_timeout` and nora sets no `statement_timeout`, so an unbounded
#: store await wedges the room silently, which `except Exception` cannot catch.
#:
#: Two seconds because the work is one INSERT of ten small columns into a table
#: with one index. If the bound binds, the database is wedged and losing the row
#: is better than losing the room.
#:
#: Not a config key: `nora.agent` may not import `nora.config`. Injectable
#: through `__init__` as a test seam, like every other collaborator here.
DEFAULT_WRITE_TIMEOUT_SECONDS = 2.0

#: The content-block key the Chat Completions formatter refuses to carry.
#: One spelling, shared by the detector and the contract test that pins the
#: SDK's behaviour against it.
REASONING_BLOCK_KEY = "reasoningContent"

#: The request field `nora.agent.reasoning_carry` puts a prior assistant
#: message's reasoning in: the one the upstream READS (`reasoning_content` is
#: accepted and discarded). One spelling, shared by the carry and the detector
#: that judges it.
CARRIED_REASONING_FIELD = "reasoning"


def reasoning_blocks(messages: Iterable[Any] | None) -> int:
    """How many content blocks in this message list the transport will DROP.

    """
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
    """The readable text of one `reasoningContent` block; `""` for a redacted or unreadable
        one, which cannot be carried as text.
    """
    content = block.get(REASONING_BLOCK_KEY) if isinstance(block, dict) else None
    inner = content.get("reasoningText") if isinstance(content, dict) else None
    text = inner.get("text") if isinstance(inner, dict) else None
    return text if isinstance(text, str) else ""


def _carried_field(format_request: Callable[..., Any], message: Any) -> str:
    """The `reasoning` field of THIS message as the model formats it, or `""`.

    """
    from .telemetry import _REQUEST_PROBE
    token = _REQUEST_PROBE.set(True)
    try:
        request = format_request([message])
    finally:
        _REQUEST_PROBE.reset(token)
    fields = [
        entry.get(CARRIED_REASONING_FIELD) for entry in request.get("messages") or ()
        if isinstance(entry, dict) and entry.get("role") == "assistant"
    ]
    return fields[0] if len(fields) == 1 and isinstance(fields[0], str) else ""


def dropped_reasoning_blocks(model: Any, messages: Iterable[Any] | None) -> int:
    """How many reasoning blocks the request THIS model builds will drop, judged against what
        the model formats rather than predicted from the messages.
    """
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
            field = _carried_field(format_request, message)
            if not field:
                continue
            for block in message["content"]:
                text = reasoning_text(block)
                # `undash`: the dash-free model rewrites the request after formatting, and the
                # carried text is what she reads.
                if text and (text in field or undash(text) in field):
                    reached += 1
    except Exception:  # noqa: BLE001 — on the reply path, inside a hook
        log.warning("reasoning_strip: could not format the pending request")
        return blocks
    return max(blocks - reached, 0)


def _model_identity(agent: Any) -> tuple[str, str]:
    """`(model_id, reasoning_effort)` as the PROVIDER holds them right now.

    """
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
    """Counts, for ONE agent invocation, how many of its continuation model calls had their
        reasoning thrown away by the transport.
    """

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
        # `BeforeModelCallEvent` fires inside the retry loop, so an attempt that raised is the
        # same call re-entered, not the next one.
        self._model_calls = 0
        self._continuation_calls = 0
        self._strip_calls = 0
        self._stripped_blocks = 0
        self._model = ""
        self._reasoning_effort = ""
        # `(depth, blocks)` for a call admitted and not yet settled.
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
                # Another hook already refused this pass (see the class docstring).
                self._pending = None
                return
            agent = getattr(event, "agent", None)
            messages = getattr(agent, "messages", None) or []
            model, effort = _model_identity(agent)
            # `unavailable` never overwrites `available` (R-27).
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
        """Settle the pass that just answered.

        """
        try:
            pending, self._pending = self._pending, None
            if pending is None:
                return
            if getattr(event, "exception", None) is not None:
                return
            depth, blocks = pending
            if depth <= self._last_depth:
                # The same position, asked twice.
                return
            self._last_depth = depth
            is_continuation = self._model_calls > 0
            self._model_calls += 1
            if is_continuation:
                self._continuation_calls += 1
            if blocks:
                self._strip_calls += 1
                # MAX, not a running sum: the message list only grows, so every later request
                # re-drops blocks earlier ones already lost, and a sum would count the first
                # block once per pass.
                self._stripped_blocks = max(self._stripped_blocks, blocks)
                if not is_continuation:
                    # Structurally unreachable: a `reasoningContent` block can only enter
                    # `agent.messages` from a model answer this loop received, and
                    # `nora.agent.prefill` builds plain text.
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
        """The row this turn would write, or `None` when it had no opportunity.

        """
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
        """Write the row, once, bounded, and never at the cost of the turn.

        """
        if self._flushed:
            return
        self._flushed = True
        if self._store is None:
            return
        # `None` until there is something to report.
        outcome: str | None = "failed"
        try:
            observation = self.observation
            if observation is None:
                outcome = None
                return
            if observation.strip_calls > observation.continuation_calls:
                # Cannot come from the loop.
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
                # The counter is the last thing that may take a turn down: `Metrics.inc` raises
                # `KeyError` on an undeclared name, and this runs past the stage's own `except`.
                log.exception("ReasoningStripWatch could not record its outcome")
