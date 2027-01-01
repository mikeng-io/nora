"""Shared vocabulary for Nora's API reads: outcomes, callers, scopes, pages and requests."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Generic, Literal, TypeVar

from nora.domain.identity import room_handle
from nora.domain.rollup import room_key

T = TypeVar("T")
U = TypeVar("U")


class ContractName(StrEnum):
    """Closed set of API contract namespaces."""

    GRAPH = "graph"
    INTAKE = "intake"
    PRESENCE = "presence"
    FILES = "files"
    MANAGEMENT = "management"
    SYSTEM = "system"
    PLATFORM = "platform"
    SOURCES = "sources"
    VOICE = "voice"
    MUSIC = "music"
    COMPUTER = "computer"


CONTRACT_NAMES: tuple[str, ...] = tuple(contract.value for contract in ContractName)

SESSION_COOKIE_NAME = "__Host-nora_session"

DEFAULT_PAGE_LIMIT = 25
MAX_PAGE_LIMIT = 50
#: The largest page any route may declare as its own maximum (`CollectionRoute.max_limit`).
LARGEST_PAGE_LIMIT = 1000
MAX_CURSOR_LENGTH = 512

_CURSOR_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class InvalidCursorError(ValueError):
    """Raised when an opaque paging cursor is malformed or does not match the order."""


class InvalidQueryError(ValueError):
    """Raised when a read's parameters, each well formed, refuse it together: a bad request."""


def encode_cursor(payload: Mapping[str, Any]) -> str:
    """Encode a cursor place mapping as a canonical unpadded URL-safe base64 token."""
    raw = json.dumps(
        dict(payload), separators=(",", ":"), sort_keys=True, ensure_ascii=True,
    ).encode("ascii")
    token = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    if len(token) > MAX_CURSOR_LENGTH:
        raise ValueError("encoded cursor exceeds maximum length")
    return token


def operation_digest(effect: Mapping[str, Any]) -> str:
    """Canonical SHA-256 of an operation's effect: what one actor's repeat must match."""
    raw = json.dumps(dict(effect), separators=(",", ":"), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def decode_cursor(token: str) -> dict[str, Any]:
    """Decode a canonical opaque paging cursor into its JSON object, or raise InvalidCursorError."""
    if (
        not isinstance(token, str)
        or not token
        or len(token) > MAX_CURSOR_LENGTH
        or not _CURSOR_TOKEN_RE.fullmatch(token)
    ):
        raise InvalidCursorError("invalid cursor")
    padded = token + ("=" * ((4 - len(token) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, binascii.Error) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != token:
        raise InvalidCursorError("invalid cursor")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if not isinstance(parsed, dict):
        raise InvalidCursorError("invalid cursor")
    return parsed


@dataclass(frozen=True)
class NamedRoom:
    """A shared room the reader may view now, under the id the rooms list gives it; `name` is None
    when it cannot be told."""

    id: str
    name: str | None

    @classmethod
    def of(
        cls, room: tuple[str, str], label: Callable[[str, str], str] | None,
        primary_room: Callable[[str, str], str] | None,
    ) -> NamedRoom:
        """`room` by the one id it is listed under, whichever of its ids it was stored with."""
        platform, stored = room
        own = primary_room(platform, stored) if primary_room is not None else stored
        name = label(platform, stored) if label is not None else ""
        return cls(room_handle(room_key(platform, own)), name or None)


class SignInStepName(StrEnum):
    """Closed set of sign-in steps on the public door."""

    CODE = "code"
    SESSION = "session"
    PROVIDER = "provider"
    PROVIDER_SESSION = "provider-session"
    WAYS = "ways"
    PASSKEY = "passkey"
    PASSKEY_SESSION = "passkey-session"
    PROOF = "proof"
    NEW_PROOF = "new-proof"
    APP = "app"
    SET_UP = "set-up"
    SET_UP_PASSKEY = "set-up-passkey"
    SET_UP_SESSION = "set-up-session"


class FreshProofStep(StrEnum):
    """What a person must do again before an act that needs fresh proof: use the second factor
    or passkey they set up (`second_factor`), or, holding none, sign in again (`sign_in`)."""

    SECOND_FACTOR = "second_factor"
    SIGN_IN = "sign_in"


class ProofWay(StrEnum):
    """Closed set of ways to prove oneself again within a session, as the `proof` sign-in step
    takes them."""

    CODE = "code"
    PASSKEY = "passkey"
    SECOND_FACTOR = "second_factor"
    HOST_CODE = "host_code"


@dataclass(frozen=True)
class MissingProof:
    """The fresh proof an act still needs: every way that would do for this person is in
    `steps`; `step` says only whether it must be one they set up. `set_up_at_host`: only
    a code that whoever runs Nora makes at the host, to set their first strong proof up with."""

    step: FreshProofStep
    steps: tuple[ProofWay, ...]
    reason: Literal["set_up_at_host"] | None = None

    def refusal(self) -> dict[str, Any]:
        """The body every refusal for want of fresh proof has."""
        return {"error": "fresh_proof_required", "step": self.step.value,
                "steps": [way.value for way in self.steps],
                **({} if self.reason is None else {"reason": self.reason})}


class ReadOutcome(StrEnum):
    """Closed three-state outcome for every API read."""

    OK = "ok"
    NOTHING_FOUND = "nothing_found"
    UNAVAILABLE = "unavailable"


READ_OUTCOMES: tuple[str, ...] = tuple(outcome.value for outcome in ReadOutcome)


class OperationOutcome(StrEnum):
    """Closed set of outcomes for every API operation."""

    COMPLETE = "complete"
    PENDING = "pending"
    DENIED = "denied"
    REJECTED = "rejected"
    UNSUPPORTED = "unsupported"
    INCOMPLETE = "incomplete"
    UNCERTAIN = "uncertain"
    UNAVAILABLE = "unavailable"


OPERATION_OUTCOMES: tuple[str, ...] = tuple(outcome.value for outcome in OperationOutcome)


class PartState(StrEnum):
    """Health state of one measured installation part."""

    OK = "ok"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


class CallerKind(StrEnum):
    """Closed set of authenticated caller kinds accepted by the API."""

    OPERATOR = "operator"
    PERSON = "person"
    SERVICE = "service"
    #: An outside model a person allowed: it acts for them, and reaches only what names it.
    MCP = "mcp"


PEOPLE = frozenset({CallerKind.PERSON})
#: Whoever is signed in, and an outside model one of them allowed. What names both is opened to it.
PEOPLE_AND_MCP = frozenset({CallerKind.PERSON, CallerKind.MCP})


SERVICE_CREDENTIAL_PREFIX = "nora_service_"
_SERVICE_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_OPERATION_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_COLLECTION_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_RECOGNISER_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class ServiceRegistration:
    """One of Nora's own services, never an identity: the contracts and `contract.kind`s it may use,
    whom it speaks for, the `contract.collection`s it may read (None is all of its contracts) and
    the one connection whose credential it is handed. Nothing it sends widens it."""

    name: str
    contracts: frozenset[ContractName]
    kinds: frozenset[str] = frozenset()
    sources: frozenset[str] = frozenset()
    platform_account: str | None = None
    collections: frozenset[str] | None = None
    connection: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _SERVICE_NAME_RE.fullmatch(self.name):
            raise ValueError(f"service name {self.name!r} must be lowercase letters, digits "
                             "and hyphens, starting with a letter")
        if not self.contracts:
            raise ValueError(f"service {self.name!r} is registered for no contract")
        if any(not isinstance(c, ContractName) for c in self.contracts):
            raise ValueError(f"service {self.name!r} names an unknown contract")
        for qualified in self.kinds:
            contract, _, kind = qualified.partition(".")
            if contract not in CONTRACT_NAMES or not _OPERATION_KIND_RE.fullmatch(kind):
                raise ValueError(f"service {self.name!r}: kind {qualified!r} is not "
                                 "`contract.kind` with a known contract")
            if ContractName(contract) not in self.contracts:
                raise ValueError(f"service {self.name!r}: kind {qualified!r} needs "
                                 f"{contract!r} among its contracts")
        for qualified in self.collections or ():
            contract, _, collection = qualified.partition(".")
            if not _COLLECTION_RE.fullmatch(collection) or contract not in self.contracts:
                raise ValueError(f"service {self.name!r}: collection {qualified!r} is not "
                                 "`contract.collection` of one of its contracts")
        if any(not s.strip() for s in self.sources):
            raise ValueError(f"service {self.name!r} names an empty source")
        if self.platform_account is not None and not self.platform_account.strip():
            raise ValueError(f"service {self.name!r} names an empty platform account")

    def reaches(self, contract: ContractName) -> bool:
        """Whether this service may call `contract` at all, reads included."""
        return contract in self.contracts

    def reads(self, contract: ContractName, collection: str) -> bool:
        """Whether this service may read `collection` of `contract`, by its address or a query."""
        return self.reaches(contract) and (
            self.collections is None or f"{contract.value}.{collection}" in self.collections)

    def submits(self, contract: ContractName, kind: str) -> bool:
        """Whether this service may submit operations of `kind` in `contract`."""
        return f"{contract.value}.{kind}" in self.kinds


def recogniser_digest(name: str, recogniser: str) -> bytes:
    """The digest a `sha256:` recogniser names; a missing or malformed one is refused by `name`."""
    if not isinstance(recogniser, str) or not _RECOGNISER_RE.fullmatch(recogniser):
        raise ValueError(f"{name}: its recogniser is missing or is not "
                         "`sha256:` and 64 lowercase hex digits")
    return bytes.fromhex(recogniser.removeprefix("sha256:"))


def recognise_services(
    registered: Iterable[tuple[ServiceRegistration, str]],
) -> tuple[tuple[bytes, ServiceRegistration], ...]:
    """Each service with the digest its `sha256:` recogniser names. Refuses a duplicate name, a
    missing or malformed recogniser and one credential shared by two; no message names a value."""
    entries: list[tuple[bytes, ServiceRegistration]] = []
    names: dict[bytes, str] = {}
    for registration, recogniser in registered:
        name = registration.name
        if any(known.name == name for _, known in entries):
            raise ValueError(f"service {name!r} is registered twice")
        digest = recogniser_digest(f"service {name!r}", recogniser)
        if digest in names:
            raise ValueError(f"services {names[digest]!r} and {name!r} share one credential")
        names[digest] = name
        entries.append((digest, registration))
    return tuple(entries)


@dataclass(frozen=True)
class Caller:
    """Authenticated party established once per request; a service's carries its registration and
    nothing that recognises its credential. A client sign-in's, a person's or an MCP client's,
    carries its id and the `contract.kind`s approved, `None` for all of the person's."""

    kind: CallerKind
    person_id: str | None = None
    session_id: str | None = None
    service: ServiceRegistration | None = None
    client_sign_in_id: str | None = None
    kinds: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CallerKind):
            raise ValueError(f"unknown caller kind: {self.kind!r}")
        if self.client_sign_in_id is None:
            if self.kinds is not None:
                raise ValueError("only a client sign-in's Caller names operation kinds")
        elif (self.kind not in (CallerKind.PERSON, CallerKind.MCP) or self.session_id is not None
                or not self.client_sign_in_id.strip()):
            raise ValueError("a client sign-in is a person's, and never also a session")
        if self.kind is CallerKind.MCP and (self.client_sign_in_id is None or self.kinds is None):
            raise ValueError("an MCP Caller is a client sign-in that names its operation kinds")
        if (self.kind is CallerKind.SERVICE) != isinstance(self.service, ServiceRegistration):
            raise ValueError("a service Caller, and only one, carries its ServiceRegistration")
        if self.kind in (CallerKind.PERSON, CallerKind.MCP):
            if not isinstance(self.person_id, str) or not self.person_id.strip():
                raise ValueError(f"{self.kind.value} Caller must carry a non-empty person_id")
            if self.session_id is not None and (
                not isinstance(self.session_id, str) or not self.session_id.strip()
            ):
                raise ValueError("Caller.session_id must be non-empty when set")
        else:
            if self.person_id is not None:
                raise ValueError(f"{self.kind.value} Caller must not carry a person_id")
            if self.session_id is not None:
                raise ValueError(f"{self.kind.value} Caller must not carry a session_id")

    @property
    def outside(self) -> bool:
        """Whether what is answered leaves Nora, to a model somebody else runs."""
        return self.kind is CallerKind.MCP

    @property
    def actor(self) -> tuple[str, str]:
        """Whose operation identities these are: two actors never share one, whatever kind."""
        if self.service is not None:
            return (self.kind.value, self.service.name)
        return (self.kind.value, self.person_id or "")

    def may_submit(self, contract: ContractName, kind: str) -> bool:
        """Whether the credential itself allows `kind`; what the person may do is asked apart."""
        if self.service is not None:
            return self.service.submits(contract, kind)
        return self.kinds is None or f"{contract.value}.{kind}" in self.kinds

    def require_person_id(self, context: str) -> str:
        """Return the caller's person id or raise when invoked without a person caller."""
        if self.person_id is None:
            raise ValueError(f"{context} requires a person caller")
        return self.person_id


@dataclass(frozen=True)
class ByCaller(Generic[T]):
    """One area's reads for whoever is signed in, and for an MCP client of theirs the same within
    what may leave Nora."""

    own: T
    outside: T

    def __call__(self, caller: Caller) -> T:
        return self.outside if caller.outside else self.own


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
    """Ordered slice of items with an opaque cursor; `complete` is false only when something is
    missing that following `next_cursor` will not bring. `covers` is the time the items speak for,
    from and until, where the answer states one."""

    items: tuple[T, ...]
    order: str
    next_cursor: str | None = None
    complete: bool = True
    covers: tuple[datetime, datetime] | None = None
    #: The bounds a query stopped at, each in a word of its route, where the answer states them.
    limits: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.items, tuple):
            raise TypeError("Page.items must be a tuple")
        if not self.order.strip():
            raise ValueError("Page.order must be non-empty")
        if self.next_cursor is not None and not self.next_cursor.strip():
            raise ValueError("Page.next_cursor must be non-empty when set")

    def map(self, project: Callable[[T], U]) -> Page[U]:
        """Project every item on the page while keeping paging metadata intact."""
        return Page(
            items=tuple(project(item) for item in self.items),
            order=self.order,
            next_cursor=self.next_cursor,
            complete=self.complete,
            covers=self.covers,
            limits=self.limits,
        )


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

    def map(self, project: Callable[[T], U]) -> Read[U]:
        """Project a present payload while keeping read metadata and outcome intact."""
        return Read(
            outcome=self.outcome,
            payload=project(self.payload) if self.payload is not None else None,
            observed_at=self.observed_at,
            source=self.source,
            scope=self.scope,
            failed_sources=self.failed_sources,
            complete=self.complete,
        )


@dataclass(frozen=True)
class ReadRequest:
    """Single argument every read handler receives; requires an authenticated caller."""

    caller: Caller
    item_id: str | None = None
    sub_item_id: str | None = None
    params: Any = None
    cursor: str | None = None
    limit: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.caller, Caller):
            raise TypeError("ReadRequest.caller must be a Caller")
        if self.item_id is not None and not self.item_id.strip():
            raise ValueError("ReadRequest.item_id must be non-empty when set")
        if self.sub_item_id is not None:
            if not self.sub_item_id.strip():
                raise ValueError("ReadRequest.sub_item_id must be non-empty when set")
            if self.item_id is None:
                raise ValueError("ReadRequest.sub_item_id requires item_id")
        if self.cursor is not None and not self.cursor.strip():
            raise ValueError("ReadRequest.cursor must be non-empty when set")
        if self.limit is not None and (
            isinstance(self.limit, bool)
            or not isinstance(self.limit, int)
            or not 1 <= self.limit <= LARGEST_PAGE_LIMIT
        ):
            raise ValueError(f"ReadRequest.limit must be between 1 and {LARGEST_PAGE_LIMIT}")


@dataclass(frozen=True)
class OperationRequest:
    """Single argument every operation handler receives; requires an authenticated caller."""

    caller: Caller
    payload: Any

    def __post_init__(self) -> None:
        if not isinstance(self.caller, Caller):
            raise TypeError("OperationRequest.caller must be a Caller")


@dataclass(frozen=True)
class OperationAnswer(Generic[T]):
    """Canonical result returned by an API operation handler."""

    outcome: OperationOutcome
    payload: T | None
    observed_at: datetime
    source: str
    scope: Scope
    failed_sources: tuple[str, ...] = ()
    complete: bool = True
    ended_own_session: bool = False
    """The session the request came with is over, so the browser is told to drop its cookie."""

    def __post_init__(self) -> None:
        if not isinstance(self.outcome, OperationOutcome):
            raise ValueError(f"unknown operation outcome: {self.outcome!r}")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("OperationAnswer.observed_at must be timezone-aware")
        if not self.source.strip():
            raise ValueError("OperationAnswer.source must be non-empty")
        if not isinstance(self.scope, Scope):
            raise TypeError("OperationAnswer.scope must be a Scope")
        if not isinstance(self.failed_sources, tuple):
            raise TypeError("OperationAnswer.failed_sources must be a tuple")
        if any(not src.strip() for src in self.failed_sources):
            raise ValueError("OperationAnswer.failed_sources entries must be non-empty")
        if self.outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN):
            if self.payload is not None:
                raise ValueError(f"{self.outcome.value} OperationAnswer must not carry a payload")
            if not self.failed_sources:
                raise ValueError(
                    f"{self.outcome.value} OperationAnswer must name at least one failed source"
                )
            if self.complete:
                raise ValueError(f"{self.outcome.value} OperationAnswer cannot be complete")
        elif self.failed_sources or not self.complete:
            raise ValueError(
                f"{self.outcome.value} OperationAnswer must be complete with no failed sources"
            )

    def map(self, project: Callable[[T], U]) -> OperationAnswer[U]:
        """Project a present payload while keeping operation metadata and outcome intact."""
        return OperationAnswer(
            outcome=self.outcome,
            payload=project(self.payload) if self.payload is not None else None,
            observed_at=self.observed_at,
            source=self.source,
            scope=self.scope,
            failed_sources=self.failed_sources,
            complete=self.complete,
            ended_own_session=self.ended_own_session,
        )
