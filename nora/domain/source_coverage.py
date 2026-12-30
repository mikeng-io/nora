"""Whether a source could have observed a change throughout an interval.

A `CoverageReference` states what a result tested, so code can read the same
evidence and apply the same rule again (docs/design/cognition/observation.md
«Source coverage»). It names no reading and grants no access.
"""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from nora.domain.rollup import HealthRow
from nora.domain.rollup_response import adapter_up, polls_healthy

CoverageState = Literal["covered", "outage", "unknown"]
#: `presence_event`: the circle polled around a boundary. `silence`: every source over a
#: person's silent days, a platform reporting throughout. `deadline`: every source healthy, with a
#: reading inside the window.
CoverageRule = Literal["presence_event", "silence", "deadline", "activity"]
Source = tuple[str, str]

HEALTHY_OUTCOMES = ("up", "ok")
#: A reading that could not be taken says nothing about the source.
_UNREAD = "unknown"


@dataclass(frozen=True, slots=True)
class CoverageReference:
    rule: CoverageRule
    sources: tuple[Source, ...]
    from_ms: int
    to_ms: int
    #: The newest observation time the test could use.
    observed_ms: int
    #: The watermark: the newest recording time the test could use.
    recorded_ms: int
    max_gap_ms: int
    state: CoverageState = "unknown"

    @property
    def reads_to_ms(self) -> int:
        """The newest reading the rule may use after its interval."""
        if self.rule == "presence_event":
            return min(self.to_ms + self.max_gap_ms, self.observed_ms)
        return self.observed_ms

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, value: Mapping[str, Any]) -> "CoverageReference":
        sources = tuple((source, scope) for source, scope in value["sources"])
        return cls(**{**value, "sources": sources})


def judge(reference: CoverageReference, rows: Sequence[HealthRow]) -> CoverageReference:
    """`reference` with the state its rule gives `rows`."""
    if reference.from_ms > reference.to_ms:
        return replace(reference, state="unknown")
    covered = bool(reference.sources) and all(
        _source_covered(reference, rows, source) for source in reference.sources
    )
    return concluded(reference, rows, covered=covered)


def concluded(
    reference: CoverageReference, rows: Sequence[HealthRow], *, covered: bool,
) -> CoverageReference:
    """Keep a recorded outage apart from evidence that is merely missing."""
    if covered:
        return replace(reference, state="covered")
    outage = any(_recorded_outage(reference, rows, source) for source in reference.sources)
    return replace(reference, state="outage" if outage else "unknown")


def _source_covered(
    reference: CoverageReference, rows: Sequence[HealthRow], source: Source,
) -> bool:
    name, scope = source
    start, end = reference.from_ms, reference.to_ms
    if reference.rule == "deadline" and not any(
        (row.source, row.scope) == source and start <= row.at_ms <= end for row in rows
    ):
        return False
    if reference.rule == "activity":
        return _read_throughout(reference, rows, source)
    if name == "presence":
        return polls_healthy(
            rows, scope=scope, start_ms=start, end_ms=end,
            max_gap_ms=reference.max_gap_ms, require_preceding=True,
        )
    if not adapter_up(rows, platform=name, start_ms=start, end_ms=end, require_preceding=True):
        return False
    # An absence rests on what a platform did not report, so it must have reported throughout.
    return reference.rule != "silence" or _read_throughout(reference, rows, source)


def _read_throughout(
    reference: CoverageReference, rows: Sequence[HealthRow], source: Source,
) -> bool:
    """Healthy readings from the start to the end, with no gap over the limit."""
    start, end = reference.from_ms, reference.to_ms
    mine = [r for r in rows if (r.source, r.scope) == source and r.at_ms <= end]
    entering = [r for r in mine if r.at_ms <= start]
    if not entering or entering[-1].outcome not in HEALTHY_OUTCOMES:
        return False
    last = entering[-1].at_ms
    for row in mine:
        if row.at_ms < start:
            continue
        if row.outcome not in HEALTHY_OUTCOMES or row.at_ms - last > reference.max_gap_ms:
            return False
        last = row.at_ms
    return end - last <= reference.max_gap_ms


def _recorded_outage(
    reference: CoverageReference, rows: Sequence[HealthRow], source: Source,
) -> bool:
    mine = sorted((row for row in rows if (row.source, row.scope) == source),
                  key=lambda row: row.at_ms)
    entering = [row for row in mine if row.at_ms < reference.from_ms][-1:]
    inside = [row for row in mine if reference.from_ms <= row.at_ms <= reference.to_ms]
    return any(row.outcome not in (*HEALTHY_OUTCOMES, _UNREAD) for row in (*entering, *inside))
