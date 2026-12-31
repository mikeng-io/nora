"""The access contract of `docs/design/identity/access.md`, stated once.

Its vocabulary, the one validator of a statement, the evaluator of a question
over a resource registry, and the role listings of simple access control with
their exact-fit inverse. Standard library and `nora.domain` only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Protocol


class ResourceKind(Enum):
    """The closed set of things a statement or a question can name."""

    INSTANCE = "instance"
    UNIT = "unit"
    SPACE = "space"
    GROUP_ROOM = "group_room"
    DIRECT_ROOM = "direct_room"


#: The kinds each resource may sit in; any other parent breaks its lineage.
PARENT_KINDS: Mapping[ResourceKind, frozenset[ResourceKind]] = MappingProxyType({
    ResourceKind.INSTANCE: frozenset(),
    ResourceKind.UNIT: frozenset({ResourceKind.INSTANCE}),
    ResourceKind.SPACE: frozenset({ResourceKind.UNIT}),
    ResourceKind.GROUP_ROOM: frozenset({ResourceKind.UNIT, ResourceKind.SPACE}),
    ResourceKind.DIRECT_ROOM: frozenset({ResourceKind.UNIT}),
})


class Action(Enum):
    """The closed set of things a statement allows or denies."""

    SPEAK = "speak"
    VIEW = "view"
    DIRECT = "direct"
    MANAGE_MEMBERS = "manage_members"
    MANAGE_GRANTS = "manage_grants"
    MANAGE_ROOMS = "manage_rooms"
    MANAGE_SETTINGS = "manage_settings"
    MANAGE_CREDENTIALS = "manage_credentials"
    DELEGATE = "delegate"


ACCESS_ACTIONS: frozenset[Action] = frozenset({Action.SPEAK, Action.VIEW, Action.DIRECT})
#: The management actions that are about the whole agent: a statement or a question names them on
#: the instance alone.
INSTANCE_ACTIONS: frozenset[Action] = frozenset(
    {Action.MANAGE_SETTINGS, Action.MANAGE_CREDENTIALS}
)
MANAGEMENT_ACTIONS: frozenset[Action] = INSTANCE_ACTIONS | {
    Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.MANAGE_ROOMS, Action.DELEGATE,
}
#: The only actions *anyone* may be allowed, and never denied.
ANYONE_ACTIONS: frozenset[Action] = frozenset({Action.SPEAK, Action.VIEW})


class Effect(Enum):
    ALLOW = "allow"
    DENY = "deny"


class Verdict(Enum):
    ALLOWED = "allowed"
    DENIED = "denied"


@dataclass(frozen=True)
class Identity:
    """A subject that is one identity, named by its identity id."""

    id: str

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip() or self.id != self.id.strip():
            raise ValueError("an identity is named by a non-blank, trimmed id")


class Anyone(Enum):
    """The reserved subject every sender matches; no identity can hold it."""

    ANYONE = "anyone"


ANYONE = Anyone.ANYONE
Subject = Identity | Anyone


@dataclass(frozen=True)
class ResourceAddress:
    """A resource's kind and stable key; a direct room is keyed on its identity."""

    kind: ResourceKind
    key: str

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip() or self.key != self.key.strip():
            raise ValueError("a resource address carries a non-blank, trimmed key")


def instance_address() -> ResourceAddress:
    """The agent itself, the one resource without a parent. Its key is no name, never changes."""
    return ResourceAddress(ResourceKind.INSTANCE, "instance")


class SourceKind(Enum):
    AUTHORED = "authored"
    DERIVED = "derived"


@dataclass(frozen=True)
class Source:
    """How a statement came to be held: authored, or derived from one named roster."""

    kind: SourceKind
    roster: str | None = None

    def __post_init__(self) -> None:
        if self.kind is SourceKind.DERIVED and (self.roster or "").strip() in ("", "authored"):
            raise ValueError("a derived source names its roster, which is never «authored»")
        if self.kind is SourceKind.AUTHORED and self.roster is not None:
            raise ValueError("an authored source names no roster")


def authored() -> Source:
    return Source(SourceKind.AUTHORED)


def derived_from(roster: str) -> Source:
    return Source(SourceKind.DERIVED, roster)


@dataclass(frozen=True)
class Statement:
    """Allows or denies a subject an action on a resource; the source never changes a verdict."""

    subject: Subject
    action: Action
    resource: ResourceAddress
    effect: Effect
    source: Source = field(default_factory=authored)


@dataclass(frozen=True)
class RegisteredResource:
    """What the registry holds for one address: its parent and whether it is retired."""

    address: ResourceAddress
    parent: ResourceAddress | None
    retired: bool = False


class ResourceRegistry(Protocol):
    """The registry as the contract reads it; `None` means never registered."""

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None: ...

    def registered(self) -> tuple[RegisteredResource, ...]: ...

    def primary_unit(self) -> ResourceAddress | None: ...

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None: ...


# --- validation -------------------------------------------------------------


class StatementRefusal(Enum):
    """Why the one validator refuses a statement."""

    NAMES_DIRECT_ROOM = "names_direct_room"
    UNREGISTERED_RESOURCE = "unregistered_resource"
    ANYONE_DENIED = "anyone_denied"
    ANYONE_DIRECT = "anyone_direct"
    ANYONE_MANAGEMENT = "anyone_management"
    DIRECT_ALLOWED_OFF_PRIMARY_UNIT = "direct_allowed_off_primary_unit"
    DIRECT_DENIED_OFF_PRIMARY_UNIT_OR_INSTANCE = "direct_denied_off_primary_unit_or_instance"
    INSTANCE_ACTION_OFF_INSTANCE = "instance_action_off_instance"


def refusal(statement: Statement, registry: ResourceRegistry) -> StatementRefusal | None:
    """The reason the contract refuses `statement`, or `None` when it is well formed.
    A retired resource is still registered, so a statement on one is accepted."""
    if statement.resource.kind is ResourceKind.DIRECT_ROOM:
        return StatementRefusal.NAMES_DIRECT_ROOM
    if registry.lookup(statement.resource) is None:
        return StatementRefusal.UNREGISTERED_RESOURCE
    if statement.subject is ANYONE:
        if statement.effect is Effect.DENY:
            return StatementRefusal.ANYONE_DENIED
        if statement.action is Action.DIRECT:
            return StatementRefusal.ANYONE_DIRECT
        if statement.action in MANAGEMENT_ACTIONS:
            return StatementRefusal.ANYONE_MANAGEMENT
    if statement.action is Action.DIRECT:
        primary = registry.primary_unit()
        if statement.effect is Effect.ALLOW and statement.resource != primary:
            return StatementRefusal.DIRECT_ALLOWED_OFF_PRIMARY_UNIT
        places = _direct_deny_places(registry)
        if statement.effect is Effect.DENY and statement.resource not in places:
            return StatementRefusal.DIRECT_DENIED_OFF_PRIMARY_UNIT_OR_INSTANCE
    if statement.action in INSTANCE_ACTIONS and statement.resource != instance_address():
        return StatementRefusal.INSTANCE_ACTION_OFF_INSTANCE
    return None


def _direct_deny_places(registry: ResourceRegistry) -> frozenset[ResourceAddress]:
    """The primary unit and the instance; empty when no unit is primary."""
    primary = registry.primary_unit()
    if primary is None:
        return frozenset()
    held = registry.lookup(primary)
    parent = held.parent if held is not None else None
    return frozenset({primary} | ({parent} if parent is not None else set()))


# --- evaluation -------------------------------------------------------------


@dataclass(frozen=True)
class Question:
    """May this sender take this action on this resource? `sender` is `None` when unresolved."""

    sender: Identity | None
    suspended: bool
    action: Action
    resource: ResourceAddress

    def __post_init__(self) -> None:
        if self.sender is None and self.suspended:
            raise ValueError("only a resolved identity can be suspended")


@dataclass(frozen=True)
class EffectiveQuestion:
    """A question reduced against the registry: active, non-retired, well-formed lineage,
    with any direct room rewritten to its identity asking `direct` on the primary unit."""

    sender: Identity | None
    action: Action
    resource: ResourceAddress
    reach: frozenset[ResourceAddress]


def resolve_question(
    question: Question, registry: ResourceRegistry
) -> EffectiveQuestion | None:
    """Reduce `question` against `registry`, or `None` when the registry alone denies it."""
    if question.sender is not None and question.suspended:
        return None
    held = registry.lookup(question.resource)
    if held is None or held.retired:
        return None
    sender = question.sender
    action = question.action
    if held.address.kind is ResourceKind.DIRECT_ROOM:
        owner = registry.direct_room_identity(question.resource)
        primary = registry.primary_unit()
        if (
            owner is None
            or sender != owner
            or primary is None
            or held.parent != primary
            or action not in ANYONE_ACTIONS
        ):
            return None
        held = registry.lookup(primary)
        if held is None or held.retired:
            return None
        action = Action.DIRECT
    elif action is Action.DIRECT:
        if sender is None or held.address != registry.primary_unit():
            return None
    elif (sender is None and action not in ANYONE_ACTIONS) or (
            action in INSTANCE_ACTIONS and held.address != instance_address()):
        return None
    reach = _live_lineage(held, registry)
    if reach is None:
        return None
    return EffectiveQuestion(sender=sender, action=action, resource=held.address, reach=reach)


class StatementsByPlace:
    """Statements by whom, what and where they name: a question looks at those about it alone."""

    def __init__(self, statements: Iterable[Statement]) -> None:
        self._held: dict[tuple[Subject, Action, ResourceAddress], list[Statement]] = {}
        for one in statements:
            self._held.setdefault((one.subject, one.action, one.resource), []).append(one)

    def about(self, effective: EffectiveQuestion) -> tuple[Statement, ...]:
        subjects: tuple[Subject, ...] = (
            (ANYONE,) if effective.sender is None else (effective.sender, ANYONE))
        return tuple(
            one for subject in subjects for place in effective.reach
            for one in self._held.get((subject, effective.action, place), ()))


def evaluate(
    question: Question, statements: Iterable[Statement] | StatementsByPlace,
    registry: ResourceRegistry,
) -> Verdict:
    """The contract's verdict: suspension first, then deny by default, deny wins.
    A direct room is answered by its identity's `direct` alone, never by the tree."""
    effective = resolve_question(question, registry)
    return Verdict.DENIED if effective is None else judge(effective, statements)


def judge(
    effective: EffectiveQuestion, statements: Iterable[Statement] | StatementsByPlace,
) -> Verdict:
    """The verdict on a question already reduced. The registry is not asked again: it may have
    moved since, and `statements` may hold only what the question was about then."""
    about = (statements.about(effective) if isinstance(statements, StatementsByPlace)
             else tuple(statements))
    if effective.action is Action.DIRECT:
        return _direct_verdict(effective, about)
    return _tree_verdict(effective, about)


def _direct_verdict(
    effective: EffectiveQuestion, statements: tuple[Statement, ...],
) -> Verdict:
    """`direct` on the primary unit: allowed there only, denied there or on the instance."""
    allowed = False
    for statement in statements:
        if statement.action is not Action.DIRECT or statement.subject != effective.sender:
            continue
        if statement.effect is Effect.DENY and statement.resource in effective.reach:
            return Verdict.DENIED
        if statement.effect is Effect.ALLOW and statement.resource == effective.resource:
            allowed = True
    return Verdict.ALLOWED if allowed else Verdict.DENIED


def _tree_verdict(
    effective: EffectiveQuestion, statements: tuple[Statement, ...]
) -> Verdict:
    allowed = False
    for statement in statements:
        if statement.action is not effective.action or statement.resource not in effective.reach:
            continue
        if not _covers(statement, effective.sender):
            continue
        if statement.effect is Effect.DENY:
            return Verdict.DENIED
        allowed = True
    return Verdict.ALLOWED if allowed else Verdict.DENIED


def _live_lineage(
    held: RegisteredResource, registry: ResourceRegistry
) -> frozenset[ResourceAddress] | None:
    """Its live ancestors, or `None` for a missing or misplaced parent, a cycle or no instance."""
    reach: set[ResourceAddress] = set()
    seen: set[ResourceAddress] = set()
    current = held
    while True:
        if current.address in seen:
            return None
        seen.add(current.address)
        if not current.retired:
            reach.add(current.address)
        if current.address.kind is ResourceKind.INSTANCE:
            return frozenset(reach) if current.parent is None else None
        if current.parent is None or current.parent.kind not in PARENT_KINDS[current.address.kind]:
            return None
        parent = registry.lookup(current.parent)
        if parent is None:
            return None
        current = parent


def _covers(statement: Statement, sender: Identity | None) -> bool:
    """*Anyone* covers every sender only as an allow of speak or view; an identity covers itself."""
    if statement.subject is ANYONE:
        return statement.effect is Effect.ALLOW and statement.action in ANYONE_ACTIONS
    return sender is not None and statement.subject == sender


# --- role listings ----------------------------------------------------------


@dataclass(frozen=True)
class RoomUser:
    """The user role on a group room or a whole space, for one identity or *anyone*."""

    subject: Subject
    resource: ResourceAddress

    def __post_init__(self) -> None:
        if self.resource.kind not in (ResourceKind.GROUP_ROOM, ResourceKind.SPACE):
            raise ValueError("a user is listed on a group room or a space")


@dataclass(frozen=True)
class PrivateConversationUser:
    """The user role for private conversation; only a named identity holds it."""

    identity: Identity

    def __post_init__(self) -> None:
        if not isinstance(self.identity, Identity):
            raise ValueError("private conversation is listed for named identities only")


@dataclass(frozen=True)
class Admin:
    """The admin role, listed once for the instance."""

    identity: Identity

    def __post_init__(self) -> None:
        if not isinstance(self.identity, Identity):
            raise ValueError("an admin is a named identity")


RoleListing = RoomUser | PrivateConversationUser | Admin

#: Without `manage_rooms`, for a file that lists its admins holds the rooms too, and without the
#: actions of the instance alone, which nobody holds until somebody grants them.
_ADMIN_INSTANCE_ACTIONS: tuple[Action, ...] = (
    Action.SPEAK, Action.VIEW, Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE,
)


@dataclass(frozen=True)
class Expansion:
    """The statements a set of listings stands for, and the listings that give no
    private conversation because the registry names no primary unit."""

    statements: frozenset[Statement]
    without_private_conversation: frozenset[RoleListing]


def _allow(subject: Subject, action: Action, resource: ResourceAddress) -> Statement:
    return Statement(subject, action, resource, Effect.ALLOW)


def _listing_statements(listing: RoleListing, registry: ResourceRegistry) -> frozenset[Statement]:
    primary = registry.primary_unit()
    if isinstance(listing, RoomUser):
        return frozenset(
            _allow(listing.subject, action, listing.resource) for action in ANYONE_ACTIONS
        )
    direct = (
        frozenset({_allow(listing.identity, Action.DIRECT, primary)})
        if primary is not None
        else frozenset()
    )
    if isinstance(listing, PrivateConversationUser):
        return direct
    return direct | frozenset(
        _allow(listing.identity, action, instance_address()) for action in _ADMIN_INSTANCE_ACTIONS
    )


def expand(listings: Iterable[RoleListing], registry: ResourceRegistry) -> Expansion:
    """Each listing becomes exactly its statements from the role table."""
    statements: set[Statement] = set()
    without: set[RoleListing] = set()
    has_primary = registry.primary_unit() is not None
    for listing in listings:
        statements |= _listing_statements(listing, registry)
        if not has_primary and not isinstance(listing, RoomUser):
            without.add(listing)
    return Expansion(frozenset(statements), frozenset(without))


class MisfitKind(Enum):
    """Why a statement set is not exactly some role listings."""

    DENY = "deny"
    PARTIAL_LISTING = "partial_listing"
    EXTRA_STATEMENT = "extra_statement"
    DERIVED_STATEMENT = "derived_statement"


@dataclass(frozen=True)
class Misfit:
    """One reason the fit fails, naming the statements it concerns."""

    kind: MisfitKind
    statements: frozenset[Statement]


@dataclass(frozen=True)
class ExactFit:
    """Role listings whose statements are exactly the set, or every misfit when none are.
    `listings` is empty whenever `misfits` is not. As in `Expansion`, a listing in
    `without_private_conversation` gives no `direct` because no unit is primary."""

    listings: frozenset[RoleListing]
    misfits: tuple[Misfit, ...]
    without_private_conversation: frozenset[RoleListing] = frozenset()


def fit_role_listings(statements: Iterable[Statement], registry: ResourceRegistry) -> ExactFit:
    """The inverse of `expand`. An admin's `direct` is part of the admin listing,
    so an identity that is both is returned as its admin listing alone."""
    remaining: set[Statement] = set()
    misfits: list[Misfit] = []
    for statement in sorted(set(statements), key=statement_row):
        if statement.source.kind is SourceKind.DERIVED:
            misfits.append(Misfit(MisfitKind.DERIVED_STATEMENT, frozenset({statement})))
        elif statement.effect is Effect.DENY:
            misfits.append(Misfit(MisfitKind.DENY, frozenset({statement})))
        else:
            remaining.add(statement)
    listings: set[RoleListing] = set()
    for candidate in _candidate_listings(remaining, registry):
        wanted = _listing_statements(candidate, registry)
        if wanted <= remaining:
            listings.add(candidate)
            remaining -= wanted
            continue
        # An incomplete admin is named by its instance statements alone, so its
        # `direct` can still complete a private-conversation listing.
        named = _admin_instance_part(wanted) if isinstance(candidate, Admin) else wanted
        present = remaining & named
        if present:
            misfits.append(Misfit(MisfitKind.PARTIAL_LISTING, frozenset(present)))
            remaining -= present
    for statement in sorted(remaining, key=statement_row):
        misfits.append(Misfit(MisfitKind.EXTRA_STATEMENT, frozenset({statement})))
    if misfits:
        return ExactFit(frozenset(), tuple(misfits))
    fitted = frozenset(listings)
    return ExactFit(fitted, (), expand(fitted, registry).without_private_conversation)


def _admin_instance_part(wanted: frozenset[Statement]) -> frozenset[Statement]:
    return frozenset(s for s in wanted if s.resource == instance_address())


def _candidate_listings(
    statements: set[Statement], registry: ResourceRegistry
) -> list[RoleListing]:
    """Each listing some statement belongs to; admins come first so they claim their `direct`."""
    primary = registry.primary_unit()
    admins: list[RoleListing] = []
    others: list[RoleListing] = []
    for statement in sorted(statements, key=statement_row):
        subject, resource, action = statement.subject, statement.resource, statement.action
        if isinstance(subject, Identity) and resource == instance_address() and (
            action in _ADMIN_INSTANCE_ACTIONS
        ):
            admins.append(Admin(subject))
        elif isinstance(subject, Identity) and action is Action.DIRECT and resource == primary:
            others.append(PrivateConversationUser(subject))
        elif resource.kind in (ResourceKind.GROUP_ROOM, ResourceKind.SPACE) and (
            action in ANYONE_ACTIONS and registry.lookup(resource) is not None
        ):
            others.append(RoomUser(subject, resource))
    return list(dict.fromkeys(admins + others))


def statement_row(statement: Statement) -> tuple[str, str, str, str, str, str]:
    """Subject (blank for *anyone*), resource kind and key, action, effect and source, as text."""
    subject, resource = statement.subject, statement.resource
    return (
        subject.id if isinstance(subject, Identity) else "",
        resource.kind.value, resource.key, statement.action.value, statement.effect.value,
        statement.source.roster or statement.source.kind.value,
    )
