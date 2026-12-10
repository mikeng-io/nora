"""Admit a row at a replay clock as it stood then, and count what the clock withholds.

The SQL side of the projection is `query_engine_rows.content_image`: a row's image at
the clock, shared by render and search. This is the admission side: what is hidden or
unavailable at the clock, recorded for the wake's receipt (`clock_projection`).
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from nora.memory.adapters.query_engine_rows import RowRoute
from nora.memory.domain.clock_projection import clock_projection


def at_clock(
    key: str, route: RowRoute, image: Mapping[str, Any], time: datetime | None,
    ceiling: datetime | None,
) -> Mapping[str, Any] | None:
    """`image` as a read at `ceiling` admits it, or None when the clock hides it: an event
    after the clock, or an exchange whose cited messages changed after it. A span rollup
    still accruing then is marked unavailable. Live (no `ceiling`), the image unchanged."""
    if ceiling is None:
        return image
    withheld = clock_projection()
    if (time is not None and time > ceiling) or image.get("changed_after_clock"):
        start = _instant(image.get("valid_from"))
        if withheld is not None and route.source == "graph_exchange" and (
            start is not None and start <= ceiling
        ):
            end = _instant(image.get("occurred_at"))
            spanning = end is not None and end > ceiling
            withheld.note("spanning_exchanges" if spanning else "changed_exchanges", (key,))
        return None
    if image.get("open_at_clock"):
        if withheld is not None:
            withheld.note("unavailable_spans", (key,))
        return {**image, "aggregate_unavailable": True}
    return image


def shown_assertion(asserted: datetime | None, ceiling: datetime | None) -> datetime | None:
    """A row's assertion time as a read at `ceiling` may show it: never one after the clock
    (a fold that wrote an episode when it closed, later)."""
    if ceiling is not None and asserted is not None and asserted > ceiling:
        return None
    return asserted


def _instant(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None
