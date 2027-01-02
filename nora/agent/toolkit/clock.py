from __future__ import annotations

from datetime import UTC, datetime


def utc_now() -> datetime:
    """Share a UTC clock callable because a datetime default would freeze time at import."""
    return datetime.now(UTC)
