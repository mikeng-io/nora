"""Who the people of an access question are now, before the access contract is asked."""

from __future__ import annotations

from collections.abc import Collection

from nora.domain.access_contract import Identity, Subject
from nora.domain.managed import (
    AUTHORITY_BLOCKED,
    CheckResult,
    PersonLifecycle,
    PersonStanding,
    check_denied,
    check_unavailable,
)
from nora.domain.managed_ports import BindingStore


async def current_senders(
    bindings: BindingStore, people: Collection[str], blocked: frozenset[Subject],
) -> dict[str, Identity | CheckResult]:
    """Each person's current identity, or the answer that stands in front of the contract; all of
    them from one read."""
    if not people:
        return {}
    standings = await bindings.standings_of(people)
    return {person: _recorded(person, standings[person], blocked) if person in standings
            else await _unrecorded(bindings, person, blocked) for person in people}


def _recorded(
    person_id: str, standing: PersonStanding, blocked: frozenset[Subject],
) -> Identity | CheckResult:
    canonical = standing.person.person_id
    if standing.held:
        return check_unavailable("identity-publication-pending")
    if blocked & {Identity(person_id), Identity(canonical)}:
        return check_unavailable(AUTHORITY_BLOCKED)
    return _known_as(canonical, standing.person.lifecycle)


async def _unrecorded(
    bindings: BindingStore, person_id: str, blocked: frozenset[Subject],
) -> Identity | CheckResult:
    """Whom the store holds no record of: a file installation may still list them."""
    canonical = await bindings.canonical_person(person_id)
    if blocked & {Identity(person_id), Identity(canonical or person_id)}:
        return check_unavailable(AUTHORITY_BLOCKED)
    if canonical is None:
        return check_denied("unknown-person")
    return _known_as(canonical, await bindings.person_lifecycle(canonical))


def _known_as(person_id: str, lifecycle: PersonLifecycle | None) -> Identity | CheckResult:
    if lifecycle is None:
        return check_denied("unknown-person")
    if lifecycle is PersonLifecycle.SUSPENDED:
        return check_denied("person-suspended")
    return Identity(person_id)
