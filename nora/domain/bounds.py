"""Bounded reads that say when the bound actually bit."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal, Protocol, TypeVar, get_args

log = logging.getLogger(__name__)

T = TypeVar("T")

# Every bounded read wired to this helper, named for where the bound is
# APPLIED — `store.method` — and never for the caller. `facts.standing_facts`
# would be ONE series shared by its two callers, because the caller is not
# knowable at the point of the cut and adding it would multiply cardinality to
# buy a distinction the store cannot make.
#
# This list GROWS as sites are wired, and it is deliberately not the full
# inventory of bounded reads in the repo. A member with no increment site is
# the label-level form of "a declared metric with no call site is a lie", and
# `tests/architecture/test_bounded_reads_are_counted.py` fails on one.
BoundSite = Literal[
    "audit.recent",
]

BOUND_SITES: frozenset[str] = frozenset(get_args(BoundSite))

# The one counter. Declared in `nora.obs.metric_specs`, whose help text points
# HERE for the vocabulary rather than restating it — a hand-copied vocabulary
# is exactly what drifts, and `nora_ingest_outcomes_total` already sets that
# precedent verbatim.
TRUNCATED_METRIC = "nora_bound_truncated_total"


class _Counter(Protocol):
    """`nora.obs.metrics.Metrics`' recording surface, as much of it as this
    module uses. Declared structurally because `nora.domain` is framework-free
    and may import nothing above itself (`lint-imports`' first contract)."""

    def inc(self, name: str, value: float = ..., **labels: object) -> None: ...


def over_fetch(limit: int) -> int:
    """The row count to actually ask the database for."""
    return limit + 1


def cut(
    rows: Sequence[T],
    *,
    limit: int,
    site: BoundSite,
    metrics: _Counter | None = None,
) -> tuple[T, ...]:
    """Trim an over-fetched read back to `limit`, counting when it truncated."""
    if limit <= 0:
        # BEFORE everything else. `0 > -1` is true, so an unguarded negative
        # limit FABRICATES a truncation in the one series whose whole job is
        # separating «there is nothing» from «I could not see all of it» — and
        # `rows[:-1]` silently drops a row, the exact `list[:-1]` trap both
        # wired callers' own docstrings cite as the reason for their
        # short-circuits. Unreachable from those two, which guard already; it
        # lives HERE because this helper exists to be wired to a dozen more,
        # and an invariant re-implemented by every caller is the shape that
        # produced the defect this module is about.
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
