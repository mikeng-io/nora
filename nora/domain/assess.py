"""Nightly data quality checks write reports and metrics only. Turns never consume them. A
missing tier is inapplicable because an unrun check cannot establish that data is clean.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

__all__ = [
    "DQ_CHECKS",
    "AssessReport",
    "DqCheckResult",
    "DqStatus",
]

#: Each named nightly check must have exactly one corresponding function.
DQ_CHECKS: tuple[str, ...] = (
    "cross_room_duplicate_events",
    "rollup_rebuild_divergence",
    "happened_place_mismatch",
    "sections_past_age_horizon",
    "induced_line_no_aggregate",
    "empty_lineage_rows",
)

#: Only completed checks can pass or fail. Missing prerequisites make a check inapplicable,
#: while an exception means the check itself needs attention.
DqStatus = Literal["ok", "fail", "not_applicable", "error"]


@dataclass(frozen=True, slots=True)
class DqCheckResult:
    """One check's outcome. `sample` holds at most a handful of the
    offending keys (never a body, never a member name) — enough for an
    operator to look the row up, never enough to be the finding itself."""

    check: str
    status: DqStatus
    failing: int = 0
    sample: tuple[str, ...] = ()
    detail: str = ""

    def __post_init__(self) -> None:
        if self.check not in DQ_CHECKS:
            raise ValueError(f"{self.check!r} is not a name in DQ_CHECKS")
        if self.status == "ok" and self.failing:
            raise ValueError("status=ok cannot carry a nonzero failing count")
        if self.status == "not_applicable" and self.failing:
            raise ValueError("status=not_applicable cannot carry a failing count")
        if self.status == "fail" and not self.failing:
            raise ValueError("status=fail needs a nonzero failing count")
        if self.status == "error" and self.failing:
            raise ValueError("status=error cannot carry a failing count")


@dataclass(frozen=True, slots=True)
class AssessReport:
    """One row of `assess_report`: one nightly run's results, kept as
    written — Assess never rewrites a report, it writes the next one
    (`nora.infra.sql.history.APPEND_ONLY`)."""

    kind: Literal["nightly_dq"]
    run_at_ms: int
    results: tuple[DqCheckResult, ...] = field(default_factory=tuple)

    @property
    def failing_checks(self) -> tuple[str, ...]:
        return tuple(r.check for r in self.results if r.status == "fail")

    @property
    def errored_checks(self) -> tuple[str, ...]:
        return tuple(r.check for r in self.results if r.status == "error")

    @property
    def total_failing(self) -> int:
        return sum(r.failing for r in self.results)
