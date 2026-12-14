"""Keep completed calls and reservations separate. Parallel siblings must see in-flight spend, while
failures and vetoes release capacity for correction."""

from __future__ import annotations

from collections.abc import Mapping

__all__ = ["CallLedger"]


class CallLedger:
    """Track completed and admitted calls for one invocation. Create a fresh ledger for each
    loop."""

    def __init__(self, budgets: Mapping[str, int]) -> None:
        self._budgets = dict(budgets)
        self._counts: dict[str, int] = dict.fromkeys(self._budgets, 0)
        self._in_flight: dict[str, int] = {}
        # Which CALL each outstanding reservation belongs to, keyed by the
        # SDK's `toolUseId`. See `release`.
        self._reserved: dict[str, str] = {}

    @property
    def counts(self) -> dict[str, int]:
        """Read live completed counts. Write through record to preserve accounting."""
        return self._counts

    def knows(self, tool_name: str) -> bool:
        """Check membership before the ceiling so an invented name gets an unknown-tool veto instead
        of a zero-budget warning."""
        return tool_name in self._budgets

    def record(self, tool_name: str) -> None:
        """Count a call that RAN. Never called for a vetoed or failed one."""
        if tool_name in self._counts:
            self._counts[tool_name] += 1

    def reserve(self, tool_name: str, *, ref: str = "") -> None:
        """Reserve by SDK toolUseId so parallel calls consume budget immediately and release
        independently."""
        if tool_name not in self._counts:
            return
        self._in_flight[tool_name] = self._in_flight.get(tool_name, 0) + 1
        if ref:
            self._reserved[ref] = tool_name

    def release(self, tool_name: str, *, ref: str = "") -> None:
        """Release only this reference because vetoed calls also fire the after hook and must leave
        sibling reservations intact."""
        if ref:
            name = self._reserved.pop(ref, None)
            if name is None:
                return
            tool_name = name
        if self._in_flight.get(tool_name):
            self._in_flight[tool_name] -= 1

    def spent(self, tool_name: str) -> int:
        """Quote completed and in-flight calls together so a parallel veto reports the count that
        triggered it."""
        return self._counts.get(tool_name, 0) + self._in_flight.get(tool_name, 0)

    def at_ceiling(self, tool_name: str) -> bool:
        """Has this tool no call left? Fail-closed for a tool with no budget:
        an unknown name has a ceiling of 0 and is therefore always at it."""
        return self.spent(tool_name) >= self._budgets.get(tool_name, 0)
