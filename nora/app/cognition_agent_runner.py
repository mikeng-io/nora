"""Delegate production cognition passes to the shared Dreamer runtime."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from nora.agent.dream_guard import DreamGuard
from nora.agent.dreamer import (
    AdaptorBudget,
    DreamerRuntime,
    as_strands_tools,
)
from nora.agent.surface import ToolSurface
from nora.app.agent_runner import DEFAULT_MAX_TRACE_CHARS
from nora.domain.stimuli import LIMIT_STOP_REASONS
from nora.obs.metrics import Metrics
from nora.obs.tracing import TRACE_KIND, annotate, span

log = logging.getLogger("nora.app.cognition_agent_runner")

__all__ = [
    "SESSION_TOKENS", "CognitionAgentRunner", "CognitionRunResult", "DreamerAgentRunner",
    "TokenSpend", "as_strands_tools",
]


@dataclass(frozen=True)
class CognitionRunResult:
    """What one model call returned. `stop_reason` is Strands' own."""

    stop_reason: str | None = None
    #: Tokens the whole loop spent; `None` when the runner could not read it, never a zero.
    total_tokens: int | None = None
    messages: tuple[dict[str, Any], ...] = ()
    requirements: dict[str, Any] = field(default_factory=dict)


class CognitionAgentRunner(Protocol):
    """The test seam: a constructor argument, never an `_fn` hook. `DreamerAgentRunner` is
    the production implementation. It RAISES on failure: a model loop that errors or runs
    out its clock must not read as a pass that returned."""

    async def run(
        self, *, system_prompt: str, prompt: str, tools: list[Any] | ToolSurface,
        budget: AdaptorBudget, trace_attributes: Mapping[str, str],
    ) -> CognitionRunResult: ...


@dataclass
class TokenSpend:
    """The tokens one pass's loop spent, as far as the runner could read them, left even
    when the loop failed or timed out. `None`: unread, never a zero."""

    total: int | None = None
    messages: tuple[dict[str, Any], ...] = ()
    requirements: dict[str, Any] = field(default_factory=dict)


#: The pass's `TokenSpend`, set around the model loop. A context variable and not a
#: parameter of `CognitionAgentRunner.run`, so every runner double still satisfies the
#: Protocol; the holder is shared by reference.
SESSION_TOKENS: contextvars.ContextVar[TokenSpend | None] = contextvars.ContextVar(
    "pass_tokens", default=None,
)


class DreamerAgentRunner:
    """Satisfies `CognitionAgentRunner` by delegating to `DreamerRuntime.run_agent`, the
    one model-invocation route."""

    def __init__(
        self, *, runtime: DreamerRuntime, metrics: Metrics | None = None,
        agent_name: str = "cognition",
        param_names: Mapping[str, frozenset[str]] | None = None,
        result_caps: Mapping[str, int] | None = None,
        bound_tool_arguments: bool = False,
    ) -> None:
        """Supply argument names and result limits to the session guard when available."""
        self._runtime = runtime
        self._metrics = metrics if metrics is not None else Metrics()
        self._agent_name = agent_name
        self._param_names = param_names
        self._bound_tool_arguments = bound_tool_arguments
        self._result_caps = dict(result_caps or {})

    async def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        tools: list[Any] | ToolSurface,
        budget: AdaptorBudget,
        trace_attributes: Mapping[str, str],
    ) -> CognitionRunResult:
        tool_names = [getattr(t, "tool_name", None) or t.__name__ for t in tools]
        surface = tools if isinstance(tools, ToolSurface) else None
        strands_tools = (
            list(surface.tools) if surface is not None else as_strands_tools(list(tools))
        )
        param_names = self._param_names
        if self._bound_tool_arguments:
            param_names = {
                tool.tool_name: frozenset(
                    tool.tool_spec["inputSchema"]["json"].get("properties", {}),
                )
                for tool in (surface if surface is not None else strands_tools)
            }
        guard = self._guard(tool_names, param_names)
        spend = SESSION_TOKENS.get() or TokenSpend()
        with span(
            "cognition.agent",
            **{TRACE_KIND: "generation", "nora.pass_kind": self._agent_name,
               **{f"nora.{k}": v for k, v in trace_attributes.items()}},
        ):
            try:
                result = await self._runtime.run_agent(
                    system_prompt=system_prompt, prompt=prompt,
                    strands_tools=strands_tools, guard=guard,
                    budget=AdaptorBudget(
                        turns=budget.turns
                        + int(surface is not None and bool(surface.shelf)),
                        total_tokens=budget.total_tokens,
                        output_tokens=budget.output_tokens,
                        timeout_seconds=budget.timeout_seconds,
                    ),
                    trace_attributes=trace_attributes,
                    agent_name=self._agent_name,
                    spend=spend,
                    max_trace_chars=DEFAULT_MAX_TRACE_CHARS,
                    tool_hooks=surface.hooks if surface is not None else (),
                )
            except TimeoutError:
                annotate(**{"nora.outcome": "timeout"})
                self._record_tokens(spend.total)
                self._metrics.inc("nora_errors_total", stage="cognition_pass")
                raise
            except asyncio.CancelledError:
                annotate(**{"nora.outcome": "cancelled"})
                self._record_tokens(spend.total)
                raise
            except Exception:
                annotate(**{"nora.outcome": "failed"})
                self._record_tokens(spend.total)
                self._metrics.inc("nora_errors_total", stage="cognition_pass")
                raise
            annotate(**{
                "nora.outcome": "failed" if result.stop_reason in LIMIT_STOP_REASONS else "ok",
                "nora.cognition.stop_reason": result.stop_reason,
            })
            self._record_tokens(result.total_tokens)
        return CognitionRunResult(
            stop_reason=result.stop_reason, total_tokens=result.total_tokens,
            messages=tuple(result.messages), requirements=dict(result.requirements),
        )

    def _record_tokens(self, total_tokens: int | None) -> None:
        attrs: dict[str, object] = {"nora.cognition.usage_known": total_tokens is not None}
        if total_tokens is not None:
            attrs["nora.cognition.tokens"] = total_tokens
            self._metrics.inc(
                "nora_cognition_pass_tokens_total",
                value=total_tokens, kind=self._agent_name,
            )
        annotate(**attrs)

    def _guard(
        self, tool_names: list[str], param_names: Mapping[str, frozenset[str]] | None,
    ) -> DreamGuard:
        """Bound sessions by their overall budgets without imposing per-tool call counts."""
        return DreamGuard(
            adaptor="cognition",
            budgets=dict.fromkeys(tool_names, 0),
            metrics=self._metrics,
            result_caps=self._result_caps,
            param_names=param_names,
            per_tool_ceilings=False,
        )
