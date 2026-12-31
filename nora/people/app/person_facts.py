"""Take what the sign-in service alone held of people into Nora's record, once for each id.

Nothing is changed there. A choice that is missing or malformed there stays unknown here. Whoever
is inactive there is suspended here: a no in either place counts. Nora's own name wins wherever she
has one, because every page and chat shows it; somebody without one gets the name given there.
"""

from __future__ import annotations

import logging
from typing import Protocol

from nora.domain.managed import (
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    complete,
    social_choice_id,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.managed_admission_identity import AdmissionIdentity

log = logging.getLogger("nora.people.person_facts")


class SignInRecord(Protocol):
    """What the sign-in service holds of one id: `denied("absent")` where it never had it."""

    async def read(self, *, external_id: str) -> tuple[Outcome, AdmissionIdentity | None]: ...


class ChoiceRecord(Protocol):
    """The first social choices of Nora's record."""

    async def unanswered(self) -> frozenset[str]:
        """Every id somebody has or had that no choice is recorded under."""
        ...

    async def record(self, person_id: str, *, reading: bool, set_by: str | None) -> None:
        """Record an id's first choice, `set_by` nobody when it stands from the registration. One
        that was made meanwhile stands."""
        ...

    async def take_later(self) -> int:
        """Take in each choice that an older Nora wrote elsewhere since, and say how many."""
        ...


async def take_person_facts(
    bindings: BindingStore, choices: ChoiceRecord, sign_in: SignInRecord,
) -> Outcome:
    """Complete once every id has a choice or is known to have none. Broken off, it goes on with
    the ids that are left, so an id's choice is recorded last."""
    asked, unknown = await choices.unanswered(), set()
    for person_id in sorted(asked):
        outcome, held = await sign_in.read(external_id=person_id)
        if held is None and (outcome.status, outcome.detail) != (OutcomeStatus.DENIED, "absent"):
            return unavailable(outcome.detail or "sign-in-service-unread")
        if held is not None:
            await _take_standing(bindings, person_id, held)
        reading, set_by = await _choice(bindings, person_id, held)
        if reading is None:
            unknown.add(person_id)
        else:
            await choices.record(person_id, reading=reading, set_by=set_by)
    if await choices.unanswered() - unknown:
        return unavailable("person-facts-not-kept")
    later = await choices.take_later()
    if asked or later:
        log.info("person facts: %d taken, %d without a choice, %d changed by an older Nora",
                 len(asked) - len(unknown), len(unknown), later)
    return complete()


async def _take_standing(
    bindings: BindingStore, person_id: str, held: AdmissionIdentity,
) -> None:
    person = await bindings.person(person_id)
    if person is None or person.person_id != person_id:
        return  # a former id: its survivor has a standing and a name of their own
    if held.state != "active" and person.lifecycle is PersonLifecycle.ACTIVE:
        await bindings.set_lifecycle(person_id=person_id, lifecycle=PersonLifecycle.SUSPENDED)
    name = held.traits.get("display_name")
    if not person.display_name.strip() and isinstance(name, str) and name.strip():
        await bindings.set_display_name(person_id=person_id, display_name=name)


async def _choice(
    bindings: BindingStore, person_id: str, held: AdmissionIdentity | None,
) -> tuple[bool | None, str | None]:
    """The choice held of an id and who made it, None for nobody."""
    if held is not None:
        social = held.traits.get("social")
        return (social if isinstance(social, bool) else None), None
    survivor = await bindings.canonical_person(person_id)
    if survivor in (None, person_id):
        return None, None
    # A former id the service never held leaves it to what the person turned on themselves.
    chose = await bindings.operation(social_choice_id(str(survivor))) is not None
    return (True, survivor) if chose else (None, None)
