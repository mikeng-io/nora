"""Resolve missing person IDs on audited rows at startup so earlier messages can enter memory. Delay
the background sweep to avoid competing with the first ingest writes. A failed sweep must not stop
startup."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from nora.domain.ports import RecordStore
from nora.obs.metrics import Metrics
from nora.persons import Persons

log = logging.getLogger("nora.app.adoption")

# Bound memory at startup. Only marked rows leave the scan, so the next restart can resume the
# backlog.
DEFAULT_SCAN_LIMIT = 1000

# Let the listener settle before the backfill contends for the store (a habit
# from SQLite's single writer; still free under Postgres). Nothing depends on
# this having finished, so a late start costs nothing.
DEFAULT_START_DELAY_SECONDS = 5.0


@dataclass(frozen=True)
class AdoptionCounts:
    """What one sweep did."""

    scanned: int = 0
    resolved: int = 0
    marked: int = 0


async def backfill(
    *,
    audit: RecordStore,
    persons: Persons,
    metrics: Metrics,
    access: Any = None,
    limit: int = DEFAULT_SCAN_LIMIT,
    start_delay_seconds: float = DEFAULT_START_DELAY_SECONDS,
) -> AdoptionCounts:
    """Adopt every unattributed audit row whose sender now maps to a person."""
    if start_delay_seconds > 0:
        await asyncio.sleep(start_delay_seconds)

    scanned = resolved = marked = 0
    try:
        rows = await audit.unattributed(limit=limit)
        scanned = len(rows)
        for row in rows:
            person = (
                await access.resolve_ref(row.platform, row.sender_id)
                if access is not None
                else persons.resolve(row.platform, row.sender_id)
            )
            if person is None:
                continue        # still unmapped — a later adoption's problem
            resolved += 1
            await audit.set_person_id(row_id=row.id, person_id=person.person_id)
            marked += 1
            metrics.inc("nora_lazy_adoptions_total", platform=row.platform)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Same discipline as `prune_loop`: a failing chore is logged and counted,
        # never fatal to the process it was spawned from.
        log.exception("lazy-adoption backfill failed after %d adopted row(s)", marked)
        metrics.inc("nora_errors_total", stage="adoption")

    counts = AdoptionCounts(scanned=scanned, resolved=resolved, marked=marked)
    # Report even zero counts to distinguish an empty backfill from a skipped run.
    log.info(
        "lazy adoption: scanned %d unattributed row(s), %d now resolve to a person, "
        "marked %d",
        counts.scanned, counts.resolved, counts.marked,
    )
    return counts
