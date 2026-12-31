"""A managed identity access over the shared fakes, holding a scenario's people and lines.

The member authority refuses a file-backed access: only managed identity keeps a direct
line's address with its first person. Member reads in tests go through this one.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccessQuestion,
    AccountState,
    Action,
    CheckResult,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    PersonLifecycle,
    Verdict,
    allowed,
    check_denied,
    check_unavailable,
    room_scope_id,
    split_room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.memory.adapters.subject_claims import SqlSubjectClaims
from nora.persons import Persons
from nora.policy import Policy
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource


class RoomViews:
    """Who may view a room, as its policy lists them, and that everybody but those `without_direct`
    may talk with Nora in private; `down`, nobody can say, and `direct_down`, not of that."""

    def __init__(self, policy: Policy | None) -> None:
        self._policy = policy
        self.down = self.direct_down = False
        self.without_direct: set[str] = set()

    async def check(self, *, scope: Scope, person_id: str, permit: Action | str) -> CheckResult:
        assert (scope.kind, permit) == (ScopeKind.UNIT, "direct")
        if self.down or self.direct_down:
            return check_unavailable("store-down")
        return check_denied() if person_id in self.without_direct else allowed()

    async def check_many(self, questions: Sequence[AccessQuestion]) -> tuple[CheckResult, ...]:
        return tuple(map(self._check, questions))

    def _check(self, question: AccessQuestion) -> CheckResult:
        if self.down:
            return check_unavailable("store-down")
        platform, room = split_room_scope_id(question.scope.id)
        held = self._policy and self._policy.conversation(platform, room)
        if question.action is not Action.VIEW or not held:
            return check_denied()
        return allowed() if held.persons is None or (
            question.person_id in held.persons) else check_denied()


class ScopeViews(RoomViews):
    """The same, by the `scopes` a test world keeps for each person and changes as it goes."""

    def __init__(self, scopes: Mapping[str, Any]) -> None:
        super().__init__(None)
        self._scopes = scopes

    async def check(self, *, scope: Scope, person_id: str, permit: Action | str) -> CheckResult:
        asked = await super().check(scope=scope, person_id=person_id, permit=permit)
        held = self._scopes.get(person_id)
        if isinstance(held, CheckResult):
            return held
        if asked.verdict is Verdict.ALLOWED and scope.id not in getattr(
                held, "direct_units", ()):
            return check_denied()
        return asked

    def _check(self, question: AccessQuestion) -> CheckResult:
        if self.down:
            return check_unavailable("store-down")
        held = self._scopes.get(question.person_id)
        if isinstance(held, CheckResult):
            return held
        return allowed() if question.action is Action.VIEW and held is not None and (
            split_room_scope_id(question.scope.id) in held.rooms) else check_denied()


@dataclass
class Circles:
    """Who shares where they are; None, nobody can say."""

    now: Mapping[str, frozenset[str]] | None

    async def circles_or_none(self) -> Mapping[str, frozenset[str]] | None:
        return self.now


def managed_member_access(
    persons: Persons, access: type[IdentityAccess] = IdentityAccess, *,
    policy: Policy | None = None, circles: Mapping[str, frozenset[str]] | None = None,
) -> tuple[FakeBindingStore, IdentityAccess]:
    """Each person of `persons`, with one bound account per platform holding their ids, in the
    rooms of `policy`, sharing where they are in `circles`; `access` is the class to build, for a
    test that watches what is asked."""
    bindings = FakeBindingStore()
    held: dict[tuple[str, str], set[str]] = {}
    for (platform, value), person in persons.index.items():
        held.setdefault((person, platform), set()).add(value)
    for person in persons.by_person:
        bindings.people[person] = ManagedPerson(person, PersonLifecycle.ACTIVE)
    for (person, platform), values in sorted(held.items()):
        account = ManagedAccount(
            f"account-{person}-{platform}", person, platform,
            frozenset(Identifier(platform, "uuid", value) for value in values),
            AccountState.BOUND,
        )
        bindings.accounts[account.account_id] = account
        for identifier in account.identifiers:
            bindings.owners[identifier] = account.account_id
    for room in policy.rooms() if policy is not None else ():
        scope = Scope(ScopeKind.ROOM, room_scope_id(room.platform, room.primary_id))
        for person in room.persons or ():
            bindings.memberships[(person, scope)] = ManagedMembership(
                person, scope, MembershipState.MEMBER, "fixture")
    registry = FakeIdentityRegistry()
    for person in persons.by_person:
        registry.identities[person] = {"id": f"kratos-{person}", "state": "active", "traits": {
            "social": person not in persons.social_off_ids()}}
    return bindings, access(
        bindings=bindings, authority=RoomViews(policy), topology=FakeTopologySource(),
        registry=registry,
        presence_accounts=None if circles is None else Circles(circles),
    )


def claims_page(
    scenario: Any, unit: str, access: IdentityAccess | None = None,
) -> SqlSubjectClaims:
    """The claims of the You page over a scenario, whose private chats with Nora are in `unit`."""
    policy = replace(scenario.policy, _primary=unit)
    access = access or managed_member_access(scenario.persons, policy=policy)[1]
    return SqlSubjectClaims(
        scenario.engine, access, LineagePolicy.from_policy(policy, access=access))
