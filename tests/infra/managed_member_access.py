"""A managed identity access over the shared fakes, holding a scenario's people and lines.

The member authority refuses a file-backed access: only managed identity keeps a direct
line's address with its first person. Member reads in tests go through this one.
"""

from __future__ import annotations

from dataclasses import replace

from nora.access import IdentityAccess
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.persons import Persons
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource


class _NoAuthority:
    """The member scope asks managed access for people and lines only, never a verdict."""


def managed_member_access(
    persons: Persons, access: type[IdentityAccess] = IdentityAccess,
) -> tuple[FakeBindingStore, IdentityAccess]:
    """Each person of `persons`, with one bound account per platform holding their ids;
    `access` is the class to build, for a test that watches what is asked of it."""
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
    return bindings, access(
        bindings=bindings, authority=_NoAuthority(), topology=FakeTopologySource(),
        registry=FakeIdentityRegistry(),
    )


async def unlink(bindings: FakeBindingStore, platform: str, value: str) -> None:
    """Revoke the account holding `value`; the address then belongs to nobody."""
    outcome = await bindings.revoke_binding(account=Identifier(platform, "uuid", value))
    assert outcome.status is OutcomeStatus.COMPLETE


async def relink(bindings: FakeBindingStore, platform: str, value: str) -> None:
    """Bind the revoked account holding `value` again, to the person it was first bound to."""
    held = bindings.accounts[bindings.owners[Identifier(platform, "uuid", value)]]
    outcome = await bindings.register(
        person=bindings.people[held.person_id],
        account=replace(held, state=AccountState.BOUND, revision=held.revision + 1),
    )
    assert outcome.status is OutcomeStatus.COMPLETE
