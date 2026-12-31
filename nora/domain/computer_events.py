"""Record starts and finishes independently of the model because its account cannot prove what
ran. Keep full requests and reference output blobs so audit rows stay small without losing
evidence. The start is written before the call, and a tool refuses a call it could not record;
a start with no finish marks a crash or restart mid-call.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

#: Attribute calls to the initiating turn or worker. The sweeper records only sessions it
#: expires.
ACTORS: frozenset[str] = frozenset({
    "tag", "fire", "cognition", "operator", "sweeper", "subagent",
})

#: The actors who wait for a turn's answer: a live turn. Every
#: other actor is background and never queues behind one.
LIVE_ACTORS: frozenset[str] = frozenset({"tag", "fire"})


def is_live_actor(actor: str) -> bool:
    return actor in LIVE_ACTORS
DREAMER_ACTOR_PREFIX = "dreamer:"

#: The Dreamer adaptor whose tools identify people by id.
COGNITION_ADAPTOR = "cognition"

#: How the call reached the computer (`ComputerEvent.path`). `direct` is a
#: tool call from Nora's own loop; `subagent` is a call made by a background
#: worker acting on her behalf.
CALL_PATHS: frozenset[str] = frozenset({"direct", "subagent"})


#: The two rows of one operation (`ComputerEvent.phase`).
PHASES: frozenset[str] = frozenset({"started", "finished"})

#: Cancellation can record a finish. Shutdown can interrupt the append itself, leaving a start
#: as crash evidence.
STARTED = "started"
CANCELLED = "cancelled"


def valid_actor(actor: str) -> bool:
    return actor in ACTORS or (
        actor.startswith(DREAMER_ACTOR_PREFIX) and len(actor) > len(DREAMER_ACTOR_PREFIX)
    )


class NaiveComputerEventDatetimeError(ValueError):
    """A datetime reached `ComputerEventStore` without a timezone."""


def ensure_utc_event(value: datetime, *, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveComputerEventDatetimeError(
            f"{field} must be timezone-aware; got naive {value!r}."
        )
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ComputerEvent:
    """Pair start and finish by operation id. Hashes identify file changes and blob references
    retain complete output without inflating the audit row.
    """

    id: UUID
    operation_id: UUID
    phase: str
    created_at: datetime
    started_at: datetime
    finished_at: datetime | None
    actor: str
    requester_person_id: str | None
    platform: str
    conversation_id: str
    conversation_type: str
    tag_id: str
    scope: str
    tool: str
    path: str
    trace_id: str
    span_id: str
    status: str
    request: Mapping[str, Any] = field(default_factory=dict)
    result: Mapping[str, Any] = field(default_factory=dict)
    output_ref: Mapping[str, Any] = field(default_factory=dict)
    #: None means no session was recorded, including calls that could not open one.
    session_id: UUID | None = None

    def __post_init__(self) -> None:
        if not valid_actor(self.actor):
            raise ValueError(f"unknown computer_events actor {self.actor!r}")
        if self.path not in CALL_PATHS:
            raise ValueError(f"unknown computer_events path {self.path!r}")
        if self.phase not in PHASES:
            raise ValueError(f"unknown computer_events phase {self.phase!r}")
        if (self.phase == "started") != (self.finished_at is None):
            raise ValueError("a started row has no finished_at; a finished row has one")


def normalise_computer_event(event: ComputerEvent) -> ComputerEvent:
    return replace(
        event,
        created_at=ensure_utc_event(event.created_at, field="created_at"),
        started_at=ensure_utc_event(event.started_at, field="started_at"),
        finished_at=(
            None if event.finished_at is None
            else ensure_utc_event(event.finished_at, field="finished_at")
        ),
        request=dict(event.request), result=dict(event.result),
        output_ref=dict(event.output_ref),
    )


@runtime_checkable
class ComputerEventStore(Protocol):
    async def append(self, event: ComputerEvent) -> None:
        """Append the supplied audit row. Storage errors propagate so the tool writer can
        account for failure without losing the turn.
        """
        ...

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
        platform: str | None = None,
    ) -> list[ComputerEvent]:
        """Read newest events since an absolute time. Supply the platform to distinguish
        networks sharing a conversation id.
        """
        ...

    async def for_scope(
        self, *, scopes: Collection[str], rooms: Collection[str], since: datetime, limit: int,
    ) -> list[ComputerEvent]:
        """The newest rows that `rooms` (`platform:conversation_id`) asked for on the computers
        `scopes`; origin stays unchanged."""
        ...

    async def for_session(
        self, *, session_id: UUID, rooms: Collection[str], limit: int,
    ) -> list[ComputerEvent]:
        """The newest `limit` rows of one computer session that `rooms` asked for, newest first:
        what a session's progress is derived from (`derive_progress`)."""
        ...

    async def orphaned_starts(self, *, older_than: datetime, limit: int) -> list[ComputerEvent]:
        """Return unmatched starts oldest first. Choose a cutoff beyond the longest possible
        call to avoid reporting live work as interrupted.
        """
        ...
