from __future__ import annotations

from datetime import UTC, datetime

from nora.domain.prompt import HKT as _HKT  # noqa: F401  (the tool layer's zone, re-exported)


def utc_now() -> datetime:
    """Provide a reusable named UTC clock for callers without an injected time source."""
    return datetime.now(UTC)
