"""`DreamGuard` — R-7 default-deny for an agent loop with NO terminal verb."""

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
    """Model-facing veto logic for one Dreamer run."""

    def __init__(
        self, *, adaptor: str, budgets: Mapping[str, int], metrics: Metrics,
        result_caps: Mapping[str, int] | None = None,
        param_names: Mapping[str, frozenset[str]] | None = None,
        per_tool_ceilings: bool = True,
    ) -> None:
        self._adaptor = adaptor
        # `False` is the Cognition session's shape (DEC-247): the tool names
        # stay the membership set (R-7's unknown-tool veto and R-99 still
        # run) but no count vetoes a call, so a session that needs fifty
        # reads is not told «you already called X». Every other adaptor
        # keeps the default; the session's bound is rounds, tokens and time.
        self._per_tool_ceilings = per_tool_ceilings
        self._metrics = metrics
        self._ledger = CallLedger(budgets)
        # R-99: each
        # tool's accepted argument names, from `DreamToolSource.tool_param_
        # names()` (`RegistryToolSource` delegates to the same `ToolRegistry.
        # tool_param_names()` `ReplyGuard` reads — one source, two guards).
        # `None` is the rule OFF: a guard built with no tool source in scope is
        # veto-free on arguments rather than forced to invent a table.
        self._param_names = param_names
        # For the unknown-tool sentence only. The ledger is the authority on
        # membership (`knows`); this is the same set spelled for a human, held
        # once rather than re-derived on every veto.
        self._tool_names = frozenset(budgets)
        # Per-tool result size caps, enforced in `_after_tool`. The tag path's
        # results are bounded upstream by their callers; the Dreamer's are not,
        # and one unbounded page fetch could spend the run's whole token budget
        # on context. A run with no caps clamps nothing.
        self._result_caps = result_caps or {}

    def _veto(self, rule: GuardRule, message: str) -> str:
        self._metrics.inc(
            "nora_dream_guard_vetoes_total", adaptor=self._adaptor, rule=rule,
        )
        log.warning("dream guard veto %s (adaptor=%s): %s", rule, self._adaptor, message)
        return message

    def evaluate(self, tool_name: str, tool_input: dict) -> str | None:
        """The corrective sentence to cancel this call with, or None to admit it."""
        if not self._ledger.knows(tool_name):
            return self._veto(
                _R7_RULE, f"The tool {tool_name!r} does not exist. "
                       f"Use {_list_tool_names(self._tool_names)}.",
            )
        # R-99: the
        # SAME check `ReplyGuard.evaluate` runs, from the SAME function
        # (`nora.agent.guards.unknown_arguments_veto`) — see that function's
        # own docstring for the exemption and the fail-closed-on-no-data
        # reasoning, which apply here unchanged. A Dreamer pass runs native
        # tools built by the identical `build_tool_specs`, so an unknown
        # argument is as reachable from a background pass as from a tag.
        bad_arguments = unknown_arguments_veto(tool_name, tool_input, self._param_names)
        if bad_arguments is not None:
            return self._veto(_BAD_ARGUMENTS_RULE, bad_arguments)
        # Finished PLUS admitted-and-still-running, so a parallel batch is
        # measured against itself. The number quoted is the same one, because
        # «you already called it 0 time(s)» while refusing the fifth call of a
        # batch reads to a model as a reason to retry.
        if self._per_tool_ceilings and self._ledger.at_ceiling(tool_name):
            return self._veto(
                _TOOL_BUDGET_RULE, f"You already called {tool_name} "
                       f"{self._ledger.spent(tool_name)} time(s) and have that context. "
                       "Answer from what you already have.",
            )
        return None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        """Tool hooks ONLY — see the module docstring."""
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
            # ADMITTED. Held against the ceiling from here until `_after_tool`
            # releases it, so the rest of a parallel batch is measured against
            # this call too. The mutation lives HERE and not in `evaluate` on
            # purpose: `evaluate` is pure so every rule stays testable without
            # strands, and this hook is the layer that owns lifecycle.
            self._ledger.reserve(name, ref=ref)
        except Exception:
            # A guard bug must not kill an unattended run; worst case it fails
            # open, logged. Same posture as `ReplyGuard._before_tool`.
            log.exception("DreamGuard._before_tool raised; allowing the call")

    def _after_tool(self, event: Any) -> None:
        """Release the reservation, then charge the budget only if the call RAN."""
        try:
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            ref = str(tool_use.get("toolUseId") or "")
            self._ledger.release(name, ref=ref)
            if getattr(event, "exception", None) is not None:
                return                       # a failed call does not consume budget
            if getattr(event, "cancel_message", None) is not None:
                return                       # a vetoed call never ran
            self._ledger.record(name)
            cap = self._result_caps.get(name)
            if cap is not None:
                self._clamp_result(event, name, cap)
        except Exception:
            log.exception("DreamGuard._after_tool raised; ignoring")

    def _clamp_result(self, event: Any, name: str, cap: int) -> None:
        """Cut a capped tool's result text down to its cap, IN PLACE."""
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
