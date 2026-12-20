"""Shared contracts for managed bindings, authority decisions and platform discovery."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Literal

from nora.domain.identity import BoundAccount, Identifier
from nora.domain.management import (
    ACCESS_PERMITS,
    MANAGEMENT_PERMITS,
    Scope,
    ScopeKind,
)


class ManagedError(ValueError):
    """A managed-backend value that violates its contract at construction."""


def _nonblank(name: str, value: str | None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManagedError(f"{name} must be a non-blank string")
    return value


# ---------------------------------------------------------------------------
# Lifecycle states: suspended person, revoked binding and departed room stay DISTINCT.
# ---------------------------------------------------------------------------


class PersonLifecycle(Enum):
    """A canonical person's global state (`identity.md`).

    `SUSPENDED` is the installation's global hold — every check on the
    person denies, and suspension is not a claim on any account's ownership.
    """

    ACTIVE = "active"
    SUSPENDED = "suspended"


class AccountState(Enum):
    """A binding's state (`identity.md`).

    `REVOKED` ends that account's resolution to the person — other accounts
    on the person and the person itself are untouched.
    """

    BOUND = "bound"
    REVOKED = "revoked"


class MembershipState(Enum):
    """A (person, scope) membership's standing — distinct from identity
    lifecycle: leaving a room revokes no binding and suspends nobody."""

    MEMBER = "member"
    LEFT = "left"


# ---------------------------------------------------------------------------
# Outcomes: denied authoritative, unavailable a store that could not answer, incomplete owed.
# ---------------------------------------------------------------------------


class OutcomeStatus(Enum):
    COMPLETE = "complete"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class Outcome:
    """How one mutation ended. `detail` carries a machine-readable reason —
    never a store error message verbatim (those can quote private values)."""

    status: OutcomeStatus
    detail: str = ""


def complete(detail: str = "") -> Outcome:
    return Outcome(OutcomeStatus.COMPLETE, detail)


def denied(detail: str = "") -> Outcome:
    return Outcome(OutcomeStatus.DENIED, detail)


def unavailable(detail: str = "") -> Outcome:
    return Outcome(OutcomeStatus.UNAVAILABLE, detail)


def incomplete(detail: str = "") -> Outcome:
    return Outcome(OutcomeStatus.INCOMPLETE, detail)


class Verdict(Enum):
    """Keep unknown scope, denied authority and unavailable checks distinct so lookup gaps
    cannot masquerade as authorization decisions.
    """

    ALLOWED = "allowed"
    DENIED = "denied"
    UNKNOWN_SCOPE = "unknown_scope"
    UNAVAILABLE = "unavailable"


#: The `detail` of a person blocked until a change to their access is confirmed.
AUTHORITY_BLOCKED = "authority-blocked"


@dataclass(frozen=True)
class CheckResult:
    """One `check` answer: the verdict plus a machine-readable detail. A
    caller must read `verdict`, never infer allow from the absence of an
    exception — an error is `UNAVAILABLE`, never an exception-shaped allow."""

    verdict: Verdict
    detail: str = ""

    @property
    def allowed(self) -> bool:
        return self.verdict is Verdict.ALLOWED


def allowed() -> CheckResult:
    return CheckResult(Verdict.ALLOWED)


def check_denied(detail: str = "") -> CheckResult:
    return CheckResult(Verdict.DENIED, detail)


def unknown_scope(detail: str = "") -> CheckResult:
    return CheckResult(Verdict.UNKNOWN_SCOPE, detail)


def check_unavailable(detail: str = "") -> CheckResult:
    return CheckResult(Verdict.UNAVAILABLE, detail)


# ---------------------------------------------------------------------------
# The Keto encoding (`deploy/ory/keto/namespaces.ts`): declared relations only, never computed.
# ---------------------------------------------------------------------------

#: Scope kinds to their Keto namespace names — case is the OPL class name.
KETO_NAMESPACES: MappingProxyType[ScopeKind, str] = MappingProxyType(
    {
        ScopeKind.WORKSPACE: "Workspace",
        ScopeKind.UNIT: "Unit",
        ScopeKind.ROOM: "Room",
    }
)

#: The containment relations Nora publishes after validating real topology:
#: `room -> unit`, `unit -> workspace` (`authorization.md`).
CONTAINMENT_RELATIONS: MappingProxyType[ScopeKind, str] = MappingProxyType(
    {ScopeKind.UNIT: "workspace", ScopeKind.ROOM: "unit"}
)

#: Non-permit relations a mutation may carry (`member` is membership,
#: `admin` the full delegated operator, `restricted` the blanket denial).
STRUCTURAL_RELATIONS: frozenset[str] = frozenset({"member", "admin", "restricted"})


def keto_namespace(kind: ScopeKind) -> str:
    return KETO_NAMESPACES[kind]


def room_scope_id(platform: str, conversation_id: str) -> str:
    """A room scope's id: the room's `platform/conversation_id` pair, joined
    so no room can be named on the wrong platform by omitting half its key."""
    _nonblank("platform", platform)
    _nonblank("conversation_id", conversation_id)
    return f"{platform}/{conversation_id}"


def split_room_scope_id(scope_id: str) -> tuple[str, str]:
    """The inverse of `room_scope_id` — refuses a room id that does not carry
    its platform half rather than guessing one."""
    _nonblank("room scope id", scope_id)
    platform, sep, conversation_id = scope_id.partition("/")
    if not sep or not platform.strip() or not conversation_id.strip():
        raise ManagedError(
            f"room scope id {scope_id!r} must be 'platform/conversation_id'"
        )
    return platform, conversation_id


def relation_for(direction: str, permit: str) -> str:
    """The write-side relation name for one permit: `grant_<permit>` for a
    positive grant, `deny_<permit>` for an explicit restriction."""
    if permit not in ACCESS_PERMITS | MANAGEMENT_PERMITS:
        raise ManagedError(f"{permit!r} is not a declared permit")
    if direction not in ("grant", "deny"):
        raise ManagedError(f"{direction!r} is not 'grant' or 'deny'")
    return f"{direction}_{permit}"


# ---------------------------------------------------------------------------
# The records the binding store persists.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ManagedPerson:
    """Bindings establish account ownership. Kratos correlates identities and the revision
    detects concurrent changes.
    """

    person_id: str
    lifecycle: PersonLifecycle
    kratos_identity_id: str | None = None
    display_name: str = ""
    revision: int = 0

    def __post_init__(self) -> None:
        _nonblank("person_id", self.person_id)


@dataclass(frozen=True)
class ManagedAccount:
    """Stable account ids let revocations and identifier queries survive changes to the
    account's identifier set.
    """

    account_id: str
    person_id: str
    platform: str
    identifiers: frozenset[Identifier]
    state: AccountState
    label: str | None = None
    revision: int = 0

    def __post_init__(self) -> None:
        _nonblank("account_id", self.account_id)
        _nonblank("person_id", self.person_id)
        _nonblank("platform", self.platform)
        typed = frozenset(self.identifiers)
        if not typed:
            raise ManagedError("a managed account carries at least one identifier")
        platforms = {i.platform for i in typed}
        if platforms != {self.platform}:
            raise ManagedError(
                f"account {self.account_id!r}: identifiers disagree with its "
                f"platform {self.platform!r}"
            )
        object.__setattr__(self, "identifiers", typed)

    def bound_account(self) -> BoundAccount:
        """The shared contract view — what file mode's `account_for` returns."""
        return BoundAccount(
            person_id=self.person_id,
            platform=self.platform,
            identifiers=self.identifiers,
            label=self.label,
        )


@dataclass(frozen=True)
class ManagedMembership:
    """Keep independent sources of membership because a roster departure may revoke only the
    roster's support.
    """

    person_id: str
    scope: Scope
    state: MembershipState
    source: str
    revision: int = 0
    sources: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        _nonblank("person_id", self.person_id)
        _nonblank("membership source", self.source)
        object.__setattr__(self, "sources", frozenset(self.sources))


# ---------------------------------------------------------------------------
# The operation journal: effect + per-step state — a partial result stays resumable.
# ---------------------------------------------------------------------------


class OperationJournalState(Enum):
    """Incomplete operations require reconciliation after partial effects. A failed prerequisite
    revocation blocks dependent operations until recovery.
    """

    PENDING = "pending"
    INCOMPLETE = "incomplete"
    COMPLETE = "complete"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class OperationRecord:
    """The journaled state of one operation. `steps` names each store effect
    and its state (`pending`, `done`, `skipped`), so reconciliation resumes
    exactly the steps a crash or outage left — never the whole operation."""

    operation_id: str
    kind: str
    state: OperationJournalState
    steps: MappingProxyType[str, str]
    outcome: str = ""
    detail: str = ""
    snapshot: MappingProxyType[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        _nonblank("operation_id", self.operation_id)
        _nonblank("operation kind", self.kind)


@dataclass(frozen=True)
class AuthorityBlock:
    """Persist a block across restarts because an unconfirmed revocation could leave a stale
    grant usable. Checks stay unavailable until reconciliation.
    """

    person_id: str
    scope: Scope
    reason: str
    operation_id: str

    def __post_init__(self) -> None:
        _nonblank("person_id", self.person_id)
        _nonblank("block reason", self.reason)
        _nonblank("operation_id", self.operation_id)


class IdentifierConflictError(ManagedError):
    """A matchable identifier already owned by another account
    (`identity.md`: one matchable identifier, one owner). Raised rather than
    merged — discovery never proves two accounts are one person."""


class OperationConflictError(ManagedError):
    """An `operation_id` replayed with a different effect — a conflict, not
    a retry (`management.md`)."""


# ---------------------------------------------------------------------------
# Platform discovery (`identity.md` «Platform discovery and membership»).
# ---------------------------------------------------------------------------

MemberClassification = Literal["person", "bot", "unknown"]


@dataclass(frozen=True)
class ObservedMember:
    """One account's typed identifiers in a collection roster.

    `classification` retains legacy provider metadata, not an admission or
    permission rule. Missing identifiers remain unproven regardless of label.
    """

    identifiers: frozenset[Identifier]
    classification: MemberClassification = "person"

    def __post_init__(self) -> None:
        typed = frozenset(self.identifiers)
        if not typed and self.classification != "unknown":
            raise ManagedError(
                "a roster member carries at least one identifier unless "
                "it is unclassifiable"
            )
        platforms = {i.platform for i in typed}
        if len(platforms) > 1:
            raise ManagedError(
                f"a roster member cannot mix platforms {sorted(platforms)}"
            )
        object.__setattr__(self, "identifiers", typed)


@dataclass(frozen=True)
class DiscoveryCapabilities:
    """Declare discovery capabilities per adapter because roster enumeration, member events and
    sender typing vary by platform.
    """

    roster: bool
    member_events: bool
    sender_typing: bool
    # False where the only roster is a superset, so an audience="room" rule refuses to build.
    room_audience: bool


@dataclass(frozen=True)
class ObservedRows:
    """Stamp observations at the upstream read because transport arrival can be delayed. Leave
    the instant unknown if the producer cannot establish it.
    """

    rows: tuple[dict[str, Any], ...] = ()
    observed_ms: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", tuple(self.rows))


@dataclass(frozen=True)
class CollectionSnapshot:
    """Only complete, available snapshots prove departures. A failed or partial roster cannot
    establish an empty collection.
    """

    available: bool
    members: tuple[ObservedMember, ...] = ()
    complete: bool = False
    # Zero means undated evidence. It makes no claim about the Unix epoch.
    observed_ms: int = 0
    detail: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", tuple(self.members))


# ---------------------------------------------------------------------------
# Observation ordering: one producer-time policy, one durable per-source mark.
# ---------------------------------------------------------------------------

#: Clock disagreement bound on `observed_ms`: a stamp further into the
#: future than one transport timeout is a read that never happened.
_OBSERVATION_FUTURE_SKEW_MS = 30_000

#: The default departure window — one default onboarding interval.
_DEFAULT_OBSERVATION_MAX_AGE_MS = 300_000


@dataclass(frozen=True)
class ObservationFreshness:
    """Require a positive producer timestamp within future clock skew. Departures additionally
    require a complete roster no older than one sync interval.
    """

    max_age_ms: int = _DEFAULT_OBSERVATION_MAX_AGE_MS
    future_skew_ms: int = _OBSERVATION_FUTURE_SKEW_MS
    wall_clock: Callable[[], float] = time.time

    def instant(self, observed_ms: int) -> bool:
        """The stamp is usable at all: a real positive instant, never
        absent or future-dated beyond skew."""
        return (
            isinstance(observed_ms, int)
            and not isinstance(observed_ms, bool)
            and 0 < observed_ms <= self.wall_clock() * 1000 + self.future_skew_ms
        )

    def departure(self, observed_ms: int) -> bool:
        """`instant` AND fresh enough to establish absence."""
        return self.instant(observed_ms) and (
            self.wall_clock() * 1000 - observed_ms <= self.max_age_ms
        )


@dataclass(frozen=True)
class SourceObservation:
    """Order observations by producer time within each service, collection and scope. Equal
    timestamps permit identical replay only because conflicting effects cannot be ordered.
    """

    service: str
    collection: str
    scope: Scope
    observed_ms: int
    operation_id: str
    effect: str

    def __post_init__(self) -> None:
        _nonblank("service", self.service)
        if not isinstance(self.collection, str):
            raise ManagedError("an observation mark requires a collection")
        _nonblank("operation_id", self.operation_id)
        _nonblank("effect", self.effect)
        if (not isinstance(self.observed_ms, int)
                or isinstance(self.observed_ms, bool)
                or self.observed_ms <= 0):
            raise ManagedError("an observation mark requires a positive instant")
