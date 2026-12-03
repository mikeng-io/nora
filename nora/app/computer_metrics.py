"""Report the application's authenticated contact with computerd."""
from __future__ import annotations

from opentelemetry.metrics import get_meter

from nora.agent.computer_ctx import COMPUTER_AUDIT_FAILURES
from nora.domain.computer import COMPUTER_AUDIT_STAGES, COMPUTER_OPS, SandboxStatus
from nora.domain.outcomes import Outcome

__all__ = ["COMPUTER_TARGET", "ComputerMetrics"]

COMPUTER_TARGET = "computerd"
SWEEPER_AUDIT_TOOL = "computer_session"

_meter = get_meter(__name__)
_calls = _meter.create_counter(
    "nora.computer.calls",
    description="Computerd calls, by application operation and answer",
)
_up = _meter.create_gauge(
    "nora.computer.up",
    description="Whether Nora's last authenticated contact with computerd received an answer",
)


def _call_attributes(op: str, status: str) -> dict[str, str]:
    match status:
        case "ok" | "nothing_found" | "unavailable":
            outcome: Outcome = status
            return {"op": op, "outcome": outcome}
        case _:
            return {"op": op, "outcome": "unavailable", "reason": status}


class ComputerMetrics:
    """Satisfy the framework-free computer call observer port."""

    def __init__(self, *, audit_tools: frozenset[str]) -> None:
        self._audit_tools = audit_tools

    def prime(self) -> None:
        """Publish initial counter points. The gauge requires a probe or call."""
        for op in COMPUTER_OPS:
            for status in SandboxStatus:
                _calls.add(0, _call_attributes(op, status))
        for tool in sorted(self._audit_tools | {SWEEPER_AUDIT_TOOL}):
            for stage in COMPUTER_AUDIT_STAGES:
                COMPUTER_AUDIT_FAILURES.add(0, {"tool": tool, "stage": stage})

    def call(self, op: str, status: str, answered: bool) -> None:
        _calls.add(1, _call_attributes(op, status))
        self.probe(answered)

    def probe(self, answered: bool) -> None:
        _up.set(int(answered), {"target": COMPUTER_TARGET})
