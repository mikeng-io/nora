"""Calls and probes both update reachability. A disabled computer emits no samples because absence
differs from downtime. Prime counters at zero so the first failure after restart is visible to
increase()."""

from __future__ import annotations

from nora.domain.computer import (
    COMPUTER_AUDIT_STAGES,
    COMPUTER_OPS,
    SandboxStatus,
)
from nora.obs.metrics import Metrics

__all__ = ["COMPUTER_TARGET", "ComputerMetrics"]

#: The one value of `nora_computer_up`'s `target` label.
COMPUTER_TARGET = "computerd"

# Bound audit labels to actual tool names and the session sweeper.
SWEEPER_AUDIT_TOOL = "computer_session"


class ComputerMetrics:
    """Satisfies `nora.domain.computer.ComputerCallObserver`."""

    def __init__(self, metrics: Metrics, *, audit_tools: frozenset[str]) -> None:
        self._metrics = metrics
        self._audit_tools = audit_tools

    def prime(self) -> None:
        """Create every series this layer can emit, at zero. `nora_computer_up`
        is deliberately NOT created: it has no value until the first probe, and
        a 0 written here would be a lie."""
        for op in COMPUTER_OPS:
            for status in SandboxStatus:
                self._metrics.inc("nora_computer_calls_total", 0.0, op=op, status=status.value)
        for tool in sorted(self._audit_tools | {SWEEPER_AUDIT_TOOL}):
            for stage in COMPUTER_AUDIT_STAGES:
                self._metrics.inc("nora_computer_audit_failures_total", 0.0, tool=tool, stage=stage)

    def call(self, op: str, status: str, answered: bool) -> None:
        self._metrics.inc("nora_computer_calls_total", op=op, status=status)
        self._set_up(answered)

    def probe(self, answered: bool) -> None:
        self._set_up(answered)

    def _set_up(self, answered: bool) -> None:
        self._metrics.gauge("nora_computer_up", 1.0 if answered else 0.0, target=COMPUTER_TARGET)
