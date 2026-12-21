"""Shared vocabulary for Nora's API reads: outcomes, callers, scopes, pages and requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Generic, TypeVar

T = TypeVar("T")


class ContractName(StrEnum):
    """Closed set of API contract namespaces."""

    GRAPH = "graph"
    INTAKE = "intake"
    PRESENCE = "presence"
    DOCUMENTS = "documents"
    MANAGEMENT = "management"
    SYSTEM = "system"
    PLATFORM = "platform"
    SOURCES = "sources"
    VOICE = "voice"
    COMPUTER = "computer"


CONTRACT_NAMES: tuple[str, ...] = tuple(contract.value for contract in ContractName)

SESSION_COOKIE_NAME = "__Host-nora_session"


class SignInStepName(StrEnum):
    """Closed set of unauthenticated sign-in steps on the public door."""

    CODE = "code"
    SESSION = "session"


class ReadOutcome(StrEnum):
    """Closed three-state outcome for every API read."""

    OK = "ok"
    NOTHING_FOUND = "nothing_found"
    UNAVAILABLE = "unavailable"


READ_OUTCOMES: tuple[str, ...] = tuple(outcome.value for outcome in ReadOutcome)


class CallerKind(StrEnum):
    """Closed set of authenticated caller kinds accepted by the API."""

    OPERATOR = "operator"
    PERSON = "person"


@dataclass(frozen=True)
class Caller:
    """Authenticated party established once per request."""

    kind: CallerKind
    person_id: str | None = None
    session_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CallerKind):
            raise ValueError(f"unknown caller kind: {self.kind!r}")
        if self.kind is CallerKind.PERSON:
            if not isinstance(self.person_id, str) or not self.person_id.strip():
                raise ValueError("person Caller must carry a non-empty person_id")
            if self.session_id is not None and (
                not isinstance(self.session_id, str) or not self.session_id.strip()
            ):
                raise ValueError("Caller.session_id must be non-empty when set")
        else:
            if self.person_id is not None:
                raise ValueError(f"{self.kind.value} Caller must not carry a person_id")
            if self.session_id is not None:
                raise ValueError(f"{self.kind.value} Caller must not carry a session_id")


class ScopeKind(StrEnum):
    """Boundary within which an API read was evaluated."""

    INSTALLATION = "installation"
    SELF = "self"


@dataclass(frozen=True)
class Scope:
    """Read boundary reported on every API answer."""

    kind: ScopeKind

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ScopeKind):
            raise ValueError(f"unknown scope kind: {self.kind!r}")


@dataclass(frozen=True)
class Page(Generic[T]):
    """Ordered slice of items with an opaque cursor and walk completeness."""

    items: tuple[T, ...]
    order: str
    next_cursor: str | None = None
    complete: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.items, tuple):
            raise TypeError("Page.items must be a tuple")
        if not self.order.strip():
            raise ValueError("Page.order must be non-empty")
        if self.next_cursor is not None and not self.next_cursor.strip():
            raise ValueError("Page.next_cursor must be non-empty when set")


@dataclass(frozen=True)
class Read(Generic[T]):
    """Canonical result returned by a collection or one-item read handler."""

    outcome: ReadOutcome
    payload: T | None
    observed_at: datetime
    source: str
    scope: Scope
    failed_sources: tuple[str, ...] = ()
    complete: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, ReadOutcome):
            raise ValueError(f"unknown read outcome: {self.outcome!r}")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("Read.observed_at must be timezone-aware")
        if not self.source.strip():
            raise ValueError("Read.source must be non-empty")
        if not isinstance(self.scope, Scope):
            raise TypeError("Read.scope must be a Scope")
        if not isinstance(self.failed_sources, tuple):
            raise TypeError("Read.failed_sources must be a tuple")
        if any(not src.strip() for src in self.failed_sources):
            raise ValueError("Read.failed_sources entries must be non-empty")
        if self.outcome is ReadOutcome.OK:
            if self.payload is None:
                raise ValueError("ok Read must carry a payload")
        elif self.payload is not None:
            raise ValueError(f"{self.outcome.value} Read must not carry a payload")
        if self.outcome is ReadOutcome.UNAVAILABLE:
            if not self.failed_sources:
                raise ValueError("unavailable Read must name at least one failed source")
            if self.complete:
                raise ValueError("unavailable Read cannot be complete")
        if self.outcome is ReadOutcome.NOTHING_FOUND and (
            self.failed_sources or not self.complete
        ):
            raise ValueError("nothing_found Read must be complete with no failed sources")
        if self.failed_sources and self.complete:
            raise ValueError("Read with failed sources cannot be complete")


@dataclass(frozen=True)
class ReadRequest:
    """Single argument every read handler receives; requires an authenticated caller."""

    caller: Caller
    item_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.caller, Caller):
            raise TypeError("ReadRequest.caller must be a Caller")
        if self.item_id is not None and not self.item_id.strip():
            raise ValueError("ReadRequest.item_id must be non-empty when set")
