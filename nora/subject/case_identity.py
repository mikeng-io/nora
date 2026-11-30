"""Resolve case senders through the deployment's production identity roster."""

from collections.abc import Callable
from pathlib import Path

from nora.domain.models import PersonRef
from nora.persons import load_persons


def case_sender_resolver(path: Path) -> Callable[[str, str], PersonRef]:
    """Load identities once and resolve a sender on the case's platform."""
    persons = load_persons(path)

    def resolve(platform: str, sender: str) -> PersonRef:
        if person := persons.resolve(platform, sender):
            return person
        person_id = persons.subject_id_for(sender)
        if person_id in persons.by_person and persons.platform_ids(platform, person_id):
            return persons.by_person[person_id]
        raise ValueError("unknown case sender pseudonym on the anchor platform")

    return resolve
