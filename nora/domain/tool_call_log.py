"""Successful cacheable tool calls recorded as conversation-scoped graph items."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID


class NaiveToolCallLogDatetimeError(ValueError):
    """A datetime reached `ToolCallLogStore` without a timezone."""


def ensure_utc_log(value: datetime, *, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveToolCallLogDatetimeError(
            f"{field} must be timezone-aware; got naive {value!r}."
        )
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ToolCallLogEntry:
    """Keep successful calls for reuse. The tag id identifies the originating turn only while
    its transcript row survives pruning.
    """

    id: UUID
    conversation_id: str
    conversation_type: str
    tag_id: str
    tool_name: str
    tool_input: dict[str, Any]
    tool_result: dict[str, Any]
    created_at: datetime


def normalise_tool_call_log_entry(entry: ToolCallLogEntry) -> ToolCallLogEntry:
    return replace(entry, created_at=ensure_utc_log(entry.created_at, field="created_at"))


@runtime_checkable
class ToolCallLogStore(Protocol):
    async def append(self, entry: ToolCallLogEntry) -> None:
        """Append supplied records only. The writer excludes vetoed and unsuccessful calls
        before they can enter the reuse log.
        """
        ...

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
    ) -> list[ToolCallLogEntry]:
        """The last `limit` entries for `conversation_id` with `created_at
        >= since`, newest first. `since` is an absolute timestamp."""
        ...
