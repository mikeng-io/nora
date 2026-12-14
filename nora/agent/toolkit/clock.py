from __future__ import annotations

from datetime import UTC, datetime

from nora.domain.prompt import HKT as _HKT  # noqa: F401  (the tool layer's zone, re-exported)


def utc_now() -> datetime:
    """Share a UTC clock callable because a datetime default would freeze time at import."""
    return datetime.now(UTC)
