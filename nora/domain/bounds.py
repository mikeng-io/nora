"""Count truncated reads where the limit applies. An extra row in the same snapshot
distinguishes exactly N from more than N without a second query. Count cuts, never omitted rows.
A consistently clipped window needs a depth gauge to reveal growth. The counter alone tells the
model nothing about completeness.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal, Protocol, TypeVar, get_args

log = logging.getLogger(__name__)

T = TypeVar("T")

# Label by store method because the caller is unknown at the cut and would multiply series.
BoundSite = Literal[
    "audit.recent",
]

BOUND_SITES: frozenset[str] = frozenset(get_args(BoundSite))

# Keep the label vocabulary here so metric help cannot drift.
TRUNCATED_METRIC = "nora_bound_truncated_total"


class _Counter(Protocol):
    """`nora.obs.metrics.Metrics`' recording surface, as much of it as this
    module uses. Declared structurally because `nora.domain` is framework-free
    and may import nothing above itself (`lint-imports`' first contract)."""

    def inc(self, name: str, value: float = ..., **labels: object) -> None: ...


def over_fetch(limit: int) -> int:
    """Fetch one extra row with the same limit passed to cut, so a full page can be
    distinguished from a truncated one.
    """
    return limit + 1


def cut(
    rows: Sequence[T],
    *,
    limit: int,
    site: BoundSite,
    metrics: _Counter | None = None,
) -> tuple[T, ...]:
    """Trim an over-fetched page and count a cut. Validate labels at runtime because some
    callers lack static checks. Log and record unknown labels so a typo cannot break reads.
    """
    if limit <= 0:
        # Reject negatives first because even zero exceeds a negative limit and a negative slice
        # silently drops rows.
        return ()
    if site not in BOUND_SITES:
        log.warning(
            "bounded read recorded under an undeclared site %r — add it to "
            "BoundSite or fix the caller; counting it anyway", site,
        )
    kept = tuple(rows[:limit])
    if metrics is not None and len(rows) > limit:
        metrics.inc(TRUNCATED_METRIC, site=site)
    return kept
