"""What stands in for the file's people while identities are managed."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nora.domain.models import PersonRef
from nora.persons import Life360Membership, sanitize_unmapped


class EmptyPersons:
    """The Persons-shaped descriptive surface managed mode answers empty.

    File-only descriptive reads remain absent rather than falling back to files.
    Managed background populations enumerate selected memberships asynchronously.
    """

    by_person: Mapping[str, PersonRef] = {}
    life360: tuple[Life360Membership, ...] = ()

    def resolve(self, platform: str, value: str) -> None:
        return None

    def account_for(self, platform: str, kind: str, value: str) -> None:
        return None

    def direct_addresses(self, platform: str) -> frozenset[str]:
        return frozenset()

    def display_name(self, msg: Any) -> str:
        return msg.sender_name or sanitize_unmapped(msg.sender_id)

    def name_transcript(
        self, transcript: Any, *, platform: str
    ) -> Any:
        return tuple(transcript)

    def former_ids_for(self, person_id: str) -> tuple[str, ...]:
        return ()

    def subject_id_for(self, person_id: str) -> str:
        return person_id

    def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
        return frozenset()

    def room_members(self, listed: Any) -> tuple[PersonRef, ...]:
        return ()

    def social_off(self, person_id: str) -> bool:
        return True  # never volunteered: absent data opts OUT, not in

    def social_off_ids(self, among: Any = None) -> frozenset[str]:
        """Explicit candidates default to opt-out. Nobody is enumerated here, and an empty answer
        would read as «nobody is off»."""
        if among is None:
            raise SocialPreferenceUnavailableError("no opt-outs are held in this view")
        return frozenset(among)

    def instagram_handle(self, fbid: str) -> None:
        return None

    def instagram_igids(self, person_id: str) -> frozenset[str]:
        return frozenset()

    def instagram_username_owners(self, handle: str) -> frozenset[str]:
        return frozenset()


class SocialPreferenceUnavailableError(RuntimeError):
    """Unknown or unreadable preferences cannot safely imply consent or yield a partial exclusion
    set."""
