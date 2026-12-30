"""Shared pure value helpers used across domain, application, and adapter layers."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID


def now_utc() -> datetime:
    """Return the current UTC instant."""
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Return `value` normalized to UTC, attaching UTC if naive."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_uuid(raw: str) -> UUID | None:
    """Parse a UUID string, returning None on invalid input."""
    try:
        return UUID(raw)
    except ValueError:
        return None
