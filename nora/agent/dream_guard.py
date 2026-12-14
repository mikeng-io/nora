"""Guard Dreamer without a terminal send or model-call cancellation. Required tool choice would
prevent this loop stopping. Unknown tools remain denied even with unlimited counts."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Literal, get_args

from strands.hooks import (
    AfterToolCallEvent,
    BeforeToolCallEvent,
    HookProvider,
    HookRegistry,
)

from ..obs.metrics import Metrics
from .call_ledger import CallLedger
from .guards import _list_tool_names, unknown_arguments_veto

log = logging.getLogger("nora.dream_guard")

__all__ = ["GUARD_RULES", "DreamGuard", "GuardRule"]

GuardRule = Literal["R-7", "tool-budget", "R-99"]
GUARD_RULES: frozenset[str] = frozenset(get_args(GuardRule))

_R7_RULE: GuardRule = "R-7"
_TOOL_BUDGET_RULE: GuardRule = "tool-budget"
_BAD_ARGUMENTS_RULE: GuardRule = "R-99"


class DreamGuard(HookProvider):
    """Keep counters local to one run and label each veto with the responsible adaptor."""

    def __init__(
        self, *, adaptor: str, budgets: Mapping[str, int], metrics: Metrics,
        result_caps: Mapping[str, int] | None = None,
        param_names: Mapping[str, frozenset[str]] | None = None,
        per_tool_ceilings: bool = True,
    ) -> None:
        self._adaptor = adaptor
        # Cognition sessions retain membership and argument checks but rely on session budgets for
        # repeated reads.
        self._per_tool_ceilings = per_tool_ceilings
        self._metrics = metrics
        self._ledger = CallLedger(budgets)
        # Share parameter names with ReplyGuard. None explicitly disables argument checking.
        self._param_names = param_names
        # For the unknown-tool sentence only. The ledger is the authority on
        # membership (`knows`); this is the same set spelled for a human, held
        # once rather than re-derived on every veto.
        self._tool_names = frozenset(budgets)
        # A single uncapped fetch can exhaust the whole Dreamer context budget.
        self._result_caps = result_caps or {}

    def _veto(self, rule: GuardRule, message: str) -> str:
        self._metrics.inc(
            "nora_dream_guard_vetoes_total", adaptor=self._adaptor, rule=rule,
        )
        log.warning("dream guard veto %s (adaptor=%s): %s", rule, self._adaptor, message)
        return message

    def evaluate(self, tool_name: str, tool_input: dict) -> str | None:
        """Return a corrective veto for the raw model input or None to admit the call."""
        if not self._ledger.knows(tool_name):
            return self._veto(
                _R7_RULE, f"The tool {tool_name!r} does not exist. "
                       f"Use {_list_tool_names(self._tool_names)}.",
            )
        # Apply the reply guard's argument rules to native Dreamer tools too.
        bad_arguments = unknown_arguments_veto(tool_name, tool_input, self._param_names)
        if bad_arguments is not None:
            return self._veto(_BAD_ARGUMENTS_RULE, bad_arguments)
        # Include reservations in the quoted count so parallel vetoes do not invite retries.
        if self._per_tool_ceilings and self._ledger.at_ceiling(tool_name):
            return self._veto(
                _TOOL_BUDGET_RULE, f"You already called {tool_name} "
                       f"{self._ledger.spent(tool_name)} time(s) and have that context. "
                       "Answer from what you already have.",
            )
        return None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        """Register only tool hooks because this guard must never end a turn."""
        registry.add_callback(BeforeToolCallEvent, self._before_tool)
        registry.add_callback(AfterToolCallEvent, self._after_tool)

    def _before_tool(self, event: Any) -> None:
        try:
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            tool_input = tool_use.get("input") or {}
            if not name:
                return
            ref = str(tool_use.get("toolUseId") or "")
            message = self.evaluate(name, tool_input)
            if message:
                event.cancel_tool = message
                return
            # Reserve only after admission and before parallel siblings check their ceiling.
            self._ledger.reserve(name, ref=ref)
        except Exception:
            # A guard bug must not kill an unattended run; worst case it fails
            # open, logged. Same posture as `ReplyGuard._before_tool`.
            log.exception("DreamGuard._before_tool raised; allowing the call")

    def _after_tool(self, event: Any) -> None:
        """Release by call ID before charging so a veto cannot free a sibling's reservation."""
        try:
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            ref = str(tool_use.get("toolUseId") or "")
            self._ledger.release(name, ref=ref)
            if getattr(event, "exception", None) is not None:
                return                       # a failed call does not consume budget
            # Strands 1.50.2 reports vetoes without an exception, so check cancellation too.
            if getattr(event, "cancel_message", None) is not None:
                return                       # a vetoed call never ran
            self._ledger.record(name)
            cap = self._result_caps.get(name)
            if cap is not None:
                self._clamp_result(event, name, cap)
        except Exception:
            log.exception("DreamGuard._after_tool raised; ignoring")

    def _clamp_result(self, event: Any, name: str, cap: int) -> None:
        """Mark text clipping to avoid implying completeness. Leave other blocks intact."""
        result = getattr(event, "result", None)
        if not isinstance(result, dict):
            return
        content = result.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if isinstance(text, str) and len(text) > cap:
                block["text"] = (
                    text[:cap]
                    + f"\n... [truncated: this {name} result exceeded the "
                      f"{cap}-character cap; the rest was cut before it "
                      f"reached you]"
                )
