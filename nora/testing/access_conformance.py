"""The access contract's conformance cases, as plain values every backend runs.

Verdict cases pair statements or role listings over a described registry with a
question and its expected verdict; refusal cases pair a statement with the
validator's reason. The design's set and the Keto proof's contract verdicts.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from enum import Enum

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Admin,
    Effect,
    Identity,
    PrivateConversationUser,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    RoleListing,
    RoomUser,
    Statement,
    StatementRefusal,
    Subject,
    Verdict,
)
from nora.domain.resource_registry import INSTANCE


@dataclass(frozen=True)
class RegistryDescription:
    """An in-memory resource registry: every resource held, and the primary unit."""

    resources: tuple[RegisteredResource, ...]
    primary: ResourceAddress | None = None
    _index: dict[ResourceAddress, RegisteredResource] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "_index", {r.address: r for r in self.resources})

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None:
        return self._index.get(address)

    def registered(self) -> tuple[RegisteredResource, ...]:
        return self.resources

    def primary_unit(self) -> ResourceAddress | None:
        return self.primary

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None:
        if address.kind is not ResourceKind.DIRECT_ROOM or address not in self._index:
            return None
        return Identity(address.key)


class CaseGroup(Enum):
    """The design's four categories, and the proof group a carried assertion came from."""

    ROLE_LISTING = "role listing"
    UNRESOLVED_SENDER = "unresolved sender"
    DIRECT_ROOM = "direct room"
    UNREGISTERED_ADDRESS = "unregistered address"
    BROKEN_LINEAGE = "broken lineage"
    PROOF_P1 = "P1 allow reaches down, not sideways"
    PROOF_P2 = "P2 deny wins at any level"
    PROOF_P3 = "P3 deny is scoped"
    PROOF_P5 = "P5 anyone"
    PROOF_P6 = "P6 direct"
    INSTANCE_ACTION = "an action of the instance alone"


DESIGN_GROUPS = frozenset(
    {CaseGroup.ROLE_LISTING, CaseGroup.UNRESOLVED_SENDER, CaseGroup.DIRECT_ROOM,
     CaseGroup.UNREGISTERED_ADDRESS}
)


@dataclass(frozen=True)
class VerdictCase:
    """Statements and role listings over a registry, one question and its verdict."""

    name: str
    group: CaseGroup
    registry: RegistryDescription
    question: Question
    expected: Verdict
    statements: tuple[Statement, ...] = ()
    listings: tuple[RoleListing, ...] = ()


@dataclass(frozen=True)
class RefusalCase:
    """A statement the contract refuses at a write boundary, and the reason."""

    name: str
    group: CaseGroup
    registry: RegistryDescription
    statement: Statement
    expected: StatementRefusal


U = ResourceAddress(ResourceKind.UNIT, "u")
S = ResourceAddress(ResourceKind.SPACE, "s")
R = ResourceAddress(ResourceKind.GROUP_ROOM, "r")
RU = ResourceAddress(ResourceKind.GROUP_ROOM, "ru")
S2 = ResourceAddress(ResourceKind.SPACE, "s2")
R2 = ResourceAddress(ResourceKind.GROUP_ROOM, "r2")
U2 = ResourceAddress(ResourceKind.UNIT, "u2")
R3 = ResourceAddress(ResourceKind.GROUP_ROOM, "r3")
NOWHERE = ResourceAddress(ResourceKind.GROUP_ROOM, "never-registered")

ID_A, ID_B, ID_C = Identity("id-a"), Identity("id-b"), Identity("id-c")


def direct_room(identity: Identity) -> ResourceAddress:
    return ResourceAddress(ResourceKind.DIRECT_ROOM, identity.id)


def tree(*direct_identities: Identity, primary: ResourceAddress | None = U) -> RegistryDescription:
    """The proof's tree: the instance, a unit with a space, a sibling space and a
    room of its own, and a sibling unit with its room; direct rooms in the primary unit."""
    held = [
        RegisteredResource(INSTANCE, None), RegisteredResource(U, INSTANCE),
        RegisteredResource(U2, INSTANCE),
        RegisteredResource(S, U), RegisteredResource(S2, U), RegisteredResource(R, S),
        RegisteredResource(R2, S2), RegisteredResource(RU, U), RegisteredResource(R3, U2),
    ]
    if primary is not None:
        held += [RegisteredResource(direct_room(i), primary) for i in direct_identities]
    return RegistryDescription(tuple(held), primary)


TREE = tree(ID_A, ID_B)


def allow(subject: Subject, action: Action, resource: ResourceAddress) -> Statement:
    return Statement(subject, action, resource, Effect.ALLOW)


def deny(subject: Subject, action: Action, resource: ResourceAddress) -> Statement:
    return Statement(subject, action, resource, Effect.DENY)


def ask(sender: Identity | None, action: Action, resource: ResourceAddress) -> Question:
    """A question from a resolved, unsuspended identity, or from an unresolved sender."""
    return Question(sender=sender, suspended=False, action=action, resource=resource)


_YES, _NO = Verdict.ALLOWED, Verdict.DENIED
_LEVELS = ((INSTANCE, "instance"), (U, "unit"), (S, "space"), (R, "room"))


def _p1() -> list[VerdictCase]:
    g, who, cases = CaseGroup.PROOF_P1, ID_A, []
    for level, name in _LEVELS:
        grant = (allow(who, Action.SPEAK, level),)
        cases += [
            VerdictCase(f"speak on {name} reaches a room in a space", g, TREE,
                        ask(who, Action.SPEAK, R), _YES, grant),
            VerdictCase(f"speak on {name} gives no view", g, TREE,
                        ask(who, Action.VIEW, R), _NO, grant),
        ]
        if level == S:
            cases += [
                VerdictCase("space grant misses a sibling space's room", g, TREE,
                            ask(who, Action.SPEAK, R2), _NO, grant),
                VerdictCase("space grant misses the unit's own room", g, TREE,
                            ask(who, Action.SPEAK, RU), _NO, grant),
            ]
        if level == U:
            cases += [
                VerdictCase("unit grant misses a sibling unit's room", g, TREE,
                            ask(who, Action.SPEAK, R3), _NO, grant),
                VerdictCase("unit grant reaches the unit's own room", g, TREE,
                            ask(who, Action.SPEAK, RU), _YES, grant),
            ]
    return cases


def _p2() -> list[VerdictCase]:
    g, who, cases = CaseGroup.PROOF_P2, ID_A, []
    for action in (Action.SPEAK, Action.MANAGE_GRANTS, Action.MANAGE_ROOMS):
        for level, name in _LEVELS:
            cases.append(VerdictCase(f"{action.value}: allow on {name} alone", g, TREE,
                                     ask(who, action, R), _YES, (allow(who, action, level),)))
        for (a_level, a_name), (d_level, d_name) in itertools.product(_LEVELS, _LEVELS):
            cases.append(VerdictCase(
                f"{action.value}: allow on {a_name}, deny on {d_name}", g, TREE,
                ask(who, action, R), _NO,
                (allow(who, action, a_level), deny(who, action, d_level)),
            ))
    return cases


def _p3() -> list[VerdictCase]:
    g, who = CaseGroup.PROOF_P3, ID_A
    held = (*(allow(who, a, INSTANCE) for a in (
        Action.SPEAK, Action.VIEW, Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE
    )), deny(who, Action.SPEAK, S))
    cases = [VerdictCase("deny speak on space shuts speak in its room", g, TREE,
                         ask(who, Action.SPEAK, R), _NO, held)]
    cases += [
        VerdictCase(f"deny speak on space leaves {a.value} in its room", g, TREE,
                    ask(who, a, R), _YES, held)
        for a in (Action.VIEW, Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE)
    ]
    cases += [
        VerdictCase("deny speak on space leaves a sibling space's room", g, TREE,
                    ask(who, Action.SPEAK, R2), _YES, held),
        VerdictCase("deny speak on space leaves the unit's own room", g, TREE,
                    ask(who, Action.SPEAK, RU), _YES, held),
    ]
    return cases


def _p5() -> list[VerdictCase]:
    g, member, banned = CaseGroup.PROOF_P5, ID_A, ID_B
    held = (allow(ANYONE, Action.SPEAK, S), deny(banned, Action.SPEAK, R))
    return [
        VerdictCase("anyone on space admits a registered identity", g, TREE,
                    ask(member, Action.SPEAK, R), _YES, held),
        VerdictCase("anyone on space admits an unresolved sender", g, TREE,
                    ask(None, Action.SPEAK, R), _YES, held),
        VerdictCase("an identity's own deny overrides anyone", g, TREE,
                    ask(banned, Action.SPEAK, R), _NO, held),
        VerdictCase("anyone on speak gives no view", g, TREE,
                    ask(member, Action.VIEW, R), _NO, held),
        VerdictCase("anyone on one space misses its sibling", g, TREE,
                    ask(member, Action.SPEAK, R2), _NO, held),
    ]


def _p6() -> list[VerdictCase]:
    g, who, other, third = CaseGroup.PROOF_P6, ID_A, ID_B, ID_C
    first = (allow(who, Action.DIRECT, U),)
    second = (*first, allow(other, Action.SPEAK, U))
    third_held = (*second, deny(who, Action.DIRECT, INSTANCE))
    fourth = (*third_held, allow(third, Action.DIRECT, U), deny(third, Action.DIRECT, U))
    return [
        VerdictCase("direct allowed on the primary unit", g, TREE,
                    ask(who, Action.DIRECT, U), _YES, first),
        VerdictCase("direct gives no speak in the unit's rooms", g, TREE,
                    ask(who, Action.SPEAK, RU), _NO, first),
        VerdictCase("unit-wide speak gives no direct", g, TREE,
                    ask(other, Action.DIRECT, U), _NO, second),
        VerdictCase("an instance deny of direct counts on the unit", g, TREE,
                    ask(who, Action.DIRECT, U), _NO, third_held),
        VerdictCase("a unit deny of direct wins", g, TREE,
                    ask(third, Action.DIRECT, U), _NO, fourth),
    ]


def _instance_actions() -> list[VerdictCase]:
    g, who, cases = CaseGroup.INSTANCE_ACTION, ID_A, []
    for action, other in ((Action.MANAGE_SETTINGS, Action.MANAGE_CREDENTIALS),
                          (Action.MANAGE_CREDENTIALS, Action.MANAGE_SETTINGS)):
        name, held = action.value, (allow(who, action, INSTANCE),)
        cases += [
            VerdictCase(f"{name} is allowed on the instance", g, TREE,
                        ask(who, action, INSTANCE), _YES, held),
            *(VerdictCase(f"{name} reaches no {level}", g, TREE, ask(who, action, place), _NO, held)
              for place, level in _LEVELS[1:]),
            VerdictCase(f"{name} gives no {other.value}", g, TREE,
                        ask(who, other, INSTANCE), _NO, held),
            VerdictCase(f"{name} gives no delegate", g, TREE,
                        ask(who, Action.DELEGATE, INSTANCE), _NO, held),
            VerdictCase(f"a deny of {name} wins", g, TREE, ask(who, action, INSTANCE), _NO,
                        (*held, deny(who, action, INSTANCE))),
            VerdictCase(f"every older management action gives no {name}", g, TREE,
                        ask(who, action, INSTANCE), _NO, tuple(
                            allow(who, a, INSTANCE) for a in (
                                Action.MANAGE_MEMBERS, Action.MANAGE_GRANTS, Action.DELEGATE))),
            VerdictCase(f"an admin listing gives no {name}", g, TREE,
                        ask(who, action, INSTANCE), _NO, listings=(Admin(who),)),
            VerdictCase(f"an unresolved sender has no {name}", g, TREE,
                        ask(None, action, INSTANCE), _NO, held),
        ]
    return cases


def _role_listings() -> list[VerdictCase]:
    g = CaseGroup.ROLE_LISTING
    user_a = (RoomUser(ID_A, S),)
    anyone_r = (RoomUser(ANYONE, R),)
    private_a = (PrivateConversationUser(ID_A),)
    admin_a = (Admin(ID_A),)
    return [
        VerdictCase("a space user speaks in its room", g, TREE,
                    ask(ID_A, Action.SPEAK, R), _YES, listings=user_a),
        VerdictCase("a space user is not a user of a sibling space", g, TREE,
                    ask(ID_A, Action.VIEW, R2), _NO, listings=user_a),
        VerdictCase("a space user gives no private conversation", g, TREE,
                    ask(ID_A, Action.DIRECT, U), _NO, listings=user_a),
        VerdictCase("a space user cannot manage grants", g, TREE,
                    ask(ID_A, Action.MANAGE_GRANTS, R), _NO, listings=user_a),
        VerdictCase("anyone as a room user admits an identity", g, TREE,
                    ask(ID_B, Action.VIEW, R), _YES, listings=anyone_r),
        VerdictCase("anyone as a room user reaches no other room", g, TREE,
                    ask(ID_B, Action.SPEAK, RU), _NO, listings=anyone_r),
        VerdictCase("a private-conversation user has direct", g, TREE,
                    ask(ID_A, Action.DIRECT, U), _YES, listings=private_a),
        VerdictCase("a private-conversation user is no room user", g, TREE,
                    ask(ID_A, Action.SPEAK, RU), _NO, listings=private_a),
        VerdictCase("an admin manages grants in every room", g, TREE,
                    ask(ID_A, Action.MANAGE_GRANTS, R3), _YES, listings=admin_a),
        VerdictCase("an admin listing gives no manage_rooms", g, TREE,
                    ask(ID_A, Action.MANAGE_ROOMS, R3), _NO, listings=admin_a),
        VerdictCase("an admin has direct", g, TREE,
                    ask(ID_A, Action.DIRECT, U), _YES, listings=admin_a),
        VerdictCase("an admin cannot speak in another identity's direct room", g, TREE,
                    ask(ID_A, Action.SPEAK, direct_room(ID_B)), _NO, listings=admin_a),
        VerdictCase("an admin listing covers no other identity", g, TREE,
                    ask(ID_B, Action.SPEAK, R), _NO, listings=admin_a),
    ]


def _unresolved() -> list[VerdictCase]:
    g = CaseGroup.UNRESOLVED_SENDER
    return [
        VerdictCase("an unresolved sender is a user where anyone is", g, TREE,
                    ask(None, Action.SPEAK, R), _YES, listings=(RoomUser(ANYONE, S),)),
        VerdictCase("an unresolved sender matches no named identity", g, TREE,
                    ask(None, Action.SPEAK, R), _NO, listings=(RoomUser(ID_A, S),)),
        VerdictCase("an unresolved sender is never an admin", g, TREE,
                    ask(None, Action.MANAGE_MEMBERS, R), _NO,
                    listings=(Admin(ID_A), RoomUser(ANYONE, S))),
        VerdictCase("an unresolved sender has no direct", g, TREE,
                    ask(None, Action.DIRECT, U), _NO, listings=(RoomUser(ANYONE, S),)),
    ]


def _direct_rooms() -> list[VerdictCase]:
    g, own = CaseGroup.DIRECT_ROOM, direct_room(ID_A)
    private_a = (PrivateConversationUser(ID_A),)
    return [
        VerdictCase("a direct room admits its identity", g, TREE,
                    ask(ID_A, Action.SPEAK, own), _YES, listings=private_a),
        VerdictCase("a direct room shows itself to its identity", g, TREE,
                    ask(ID_A, Action.VIEW, own), _YES, listings=private_a),
        VerdictCase("a direct room refuses its identity without direct", g, TREE,
                    ask(ID_A, Action.SPEAK, own), _NO, listings=(RoomUser(ID_A, S),)),
        VerdictCase("a direct room refuses every other identity", g, TREE,
                    ask(ID_B, Action.SPEAK, own), _NO,
                    listings=(*private_a, PrivateConversationUser(ID_B))),
        VerdictCase("nobody manages a direct room, its identity included", g, TREE,
                    ask(ID_A, Action.MANAGE_GRANTS, own), _NO, listings=(Admin(ID_A),)),
        VerdictCase("an instance deny of direct closes the direct room", g, TREE,
                    ask(ID_A, Action.SPEAK, own), _NO,
                    statements=(deny(ID_A, Action.DIRECT, INSTANCE),), listings=private_a),
        VerdictCase("an unresolved sender never enters a direct room", g, TREE,
                    ask(None, Action.SPEAK, own), _NO, listings=(RoomUser(ANYONE, S),)),
    ]


def _unregistered() -> list[VerdictCase]:
    g = CaseGroup.UNREGISTERED_ADDRESS
    return [
        VerdictCase("an admin is refused on a never-registered room", g, TREE,
                    ask(ID_A, Action.SPEAK, NOWHERE), _NO, listings=(Admin(ID_A),)),
        VerdictCase("anyone is refused on a never-registered room", g, TREE,
                    ask(None, Action.VIEW, NOWHERE), _NO, listings=(RoomUser(ANYONE, S),)),
        VerdictCase("a direct room never registered is refused", g, TREE,
                    ask(ID_C, Action.SPEAK, direct_room(ID_C)), _NO,
                    listings=(PrivateConversationUser(ID_C),)),
    ]


def _broken_lineage() -> list[VerdictCase]:
    g, held = CaseGroup.BROKEN_LINEAGE, RegisteredResource
    s1 = ResourceAddress(ResourceKind.SPACE, "s1")
    above = ResourceAddress(ResourceKind.INSTANCE, "above")
    missing_space = RegistryDescription((held(INSTANCE, None), held(R, S)), U)
    return [
        VerdictCase("a room under a missing space is denied despite its allow", g, missing_space,
                    ask(ID_A, Action.SPEAK, R), _NO,
                    (allow(ID_A, Action.SPEAK, R), deny(ID_A, Action.SPEAK, INSTANCE))),
        VerdictCase("a parent cycle is denied", g,
                    RegistryDescription((held(INSTANCE, None), held(s1, S2), held(S2, s1)), U),
                    ask(ID_A, Action.SPEAK, s1), _NO, (allow(ID_A, Action.SPEAK, S2),)),
        VerdictCase("a primary unit that is its own parent gives no direct", g,
                    RegistryDescription((held(INSTANCE, None), held(U, U)), U),
                    ask(ID_A, Action.DIRECT, U), _NO, (allow(ID_A, Action.DIRECT, U),)),
        VerdictCase("an orphan room is denied despite its allow", g,
                    RegistryDescription((held(INSTANCE, None), held(R, None)), U),
                    ask(ID_A, Action.SPEAK, R), _NO, (allow(ID_A, Action.SPEAK, R),)),
        VerdictCase("an instance with a parent reaches nothing", g,
                    RegistryDescription((
                        *(r for r in TREE.resources if r.address != INSTANCE),
                        held(INSTANCE, above), held(above, None)), U),
                    ask(ID_A, Action.SPEAK, R), _NO, (allow(ID_A, Action.SPEAK, INSTANCE),)),
        VerdictCase("a room placed straight in the instance is denied despite its allow", g,
                    RegistryDescription((held(INSTANCE, None), held(R, INSTANCE)), U),
                    ask(ID_A, Action.SPEAK, R), _NO,
                    (allow(ID_A, Action.SPEAK, R), deny(ID_A, Action.SPEAK, INSTANCE))),
    ]


VERDICT_CASES: tuple[VerdictCase, ...] = tuple(
    _p1() + _p2() + _p3() + _p5() + _p6() + _instance_actions()
    + _role_listings() + _unresolved() + _direct_rooms() + _unregistered()
    + _broken_lineage()
)

REFUSAL_CASES: tuple[RefusalCase, ...] = (
    RefusalCase("anyone cannot hold a management action", CaseGroup.PROOF_P5, TREE,
                allow(ANYONE, Action.MANAGE_GRANTS, S), StatementRefusal.ANYONE_MANAGEMENT),
    RefusalCase("anyone cannot be denied", CaseGroup.PROOF_P5, TREE,
                deny(ANYONE, Action.VIEW, S), StatementRefusal.ANYONE_DENIED),
    RefusalCase("a statement naming a never-registered room is refused",
                CaseGroup.UNREGISTERED_ADDRESS, TREE,
                allow(ID_A, Action.SPEAK, NOWHERE), StatementRefusal.UNREGISTERED_RESOURCE),
    RefusalCase("a statement naming a direct room is refused", CaseGroup.DIRECT_ROOM, TREE,
                allow(ID_A, Action.SPEAK, direct_room(ID_A)), StatementRefusal.NAMES_DIRECT_ROOM),
    *(RefusalCase(f"{effect.value} of {action.value} on a {level} is refused",
                  CaseGroup.INSTANCE_ACTION, TREE, Statement(ID_A, action, place, effect),
                  StatementRefusal.INSTANCE_ACTION_OFF_INSTANCE)
      for action in (Action.MANAGE_SETTINGS, Action.MANAGE_CREDENTIALS)
      for effect in Effect for place, level in _LEVELS[1:]),
)
