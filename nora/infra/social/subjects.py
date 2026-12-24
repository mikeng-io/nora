"""Resolve social accounts from identity records and reach from room policy. Model input can
establish neither.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, Protocol

from ...domain.managed import PersonLifecycle
from ...domain.ports import SocialSubjectIndex
from ...domain.social_consent import withheld
from ...domain.social_stream import Account, Member
from ...persons import Persons

log = logging.getLogger("nora.social.subjects")


class _Room(Protocol):
    """One configured room, as far as reach is concerned. `None` is
    `persons = "*"` (`nora.policy.Conversation`)."""

    @property
    def persons(self) -> frozenset[str] | None: ...

    @property
    def unit(self) -> str: ...


class _Rooms(Protocol):
    """Every configured room (`nora.policy.Policy.conversations`)."""

    @property
    def conversations(self) -> Sequence[_Room]: ...


class PersonsSubjectIndex:
    """Use the person index and room policy directly to avoid divergent copies of identity or
    access facts.
    """

    def __init__(self, persons: Persons, policy: _Rooms) -> None:
        self._persons = persons
        self._policy = policy

    async def igids_for(self, *, person_id: str) -> frozenset[str] | None:
        """Return every registered igid. An empty set means no account and None means unreadable
        data. Only the router may select a unique account.
        """
        try:
            return frozenset(self._persons.instagram_igids(person_id))
        except Exception:
            log.exception("subject index: igid lookup failed")
            return None

    async def is_tier_zero(self, *, person_id: str) -> bool:
        """Require explicit listing because treating a wildcard as membership would authorize
        every known person.
        """
        listed = self._listed()
        return listed is not None and person_id in listed

    async def listed_in_unit(self, *, person_id: str, unit: str) -> bool:
        """Whether this unit's own rooms name the person; another unit's listing never counts."""
        listed = self._listed(unit)
        return bool(unit) and listed is not None and person_id in listed

    async def members(self) -> frozenset[str] | None:
        """Tier 0 (`is_tier_zero`'s own rule, so the two cannot disagree)
        less every person whose `identity.toml` block sets `social = false`.
        `None` when either file could not be read."""
        listed = self._listed()
        if listed is None:
            return None
        try:
            return frozenset(p for p in listed if not self._persons.social_off(p))
        except Exception:
            log.exception("subject index: social switch read failed")
            return None

    def _listed(self, unit: str | None = None) -> frozenset[str] | None:
        """Return None when policy cannot establish who is listed."""
        # ponytail: the listing is a file fact, so configured entries are the source; rooms()
        # would drop listed members whenever the directory cannot enumerate the guild.
        try:
            return frozenset(
                person
                for convo in self._policy.conversations if convo.persons is not None
                and (unit is None or convo.unit == unit)
                for person in convo.persons
            )
        except Exception:
            log.exception("subject index: membership read failed")
            return None

    async def person_for_igid(self, *, igid: str) -> str | None:
        """Verify the reverse match against the person's igids because the underlying index also
        resolves messaging ids.
        """
        try:
            ref = self._persons.resolve("instagram", igid)
            if ref is None or igid not in self._persons.instagram_igids(ref.person_id):
                return None
            return ref.person_id
        except Exception:
            log.exception("subject index: reverse lookup failed")
            return None


class ManagedSubjectIndex:
    """The same answers from the managed identity service, asked at each read. Being listed is
    being on the member list of a room or unit, the rule their posts are placed by."""

    def __init__(self, access: Any) -> None:
        self._access = access

    async def igids_for(self, *, person_id: str) -> frozenset[str] | None:
        try:
            return frozenset(await self._access.instagram_igids(person_id))
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.error("subject index: igid lookup failed: %s", type(exc).__name__)
            return None

    async def is_tier_zero(self, *, person_id: str) -> bool:
        return bool(await self._units(person_id))

    async def listed_in_unit(self, *, person_id: str, unit: str) -> bool:
        return bool(unit) and unit in await self._units(person_id)

    async def members(self) -> frozenset[str] | None:
        """Everybody active and listed, less who turned social reading off or cannot be asked."""
        try:
            listed = [ref.person_id for ref in await self._access.person_refs()
                      if await self._access.member_units(ref.person_id)]
            return frozenset(listed) - await withheld(self._access.social_off_ids, listed)
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.error("subject index: members were not read: %s", type(exc).__name__)
            return None

    async def _units(self, person_id: str) -> tuple[str, ...]:
        """The units of an active person; none when that cannot be read."""
        try:
            if await self._access.person_lifecycle(person_id) is not PersonLifecycle.ACTIVE:
                return ()
            return tuple(await self._access.member_units(person_id))
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.error("subject index: membership read failed: %s", type(exc).__name__)
            return ()

    async def person_for_igid(self, *, igid: str) -> str | None:
        try:
            account = await self._access.account_for("instagram", "igid", igid)
            person = None if account is None else await self._access.person(account.person_id)
        except Exception as exc:  # noqa: BLE001 - the message may name the person
            log.error("subject index: reverse lookup failed: %s", type(exc).__name__)
            return None
        if person is None or person.lifecycle is not PersonLifecycle.ACTIVE:
            return None
        return str(person.person_id)


async def instagram_roster(subjects: SocialSubjectIndex) -> tuple[Member, ...] | None:
    """Skip missing and ambiguous accounts because two accounts would overwrite each other's
    polling state. Return None for an unreadable index.
    """
    members = await subjects.members()
    if members is None:
        return None
    out: list[Member] = []
    for person in sorted(members):
        igids = await subjects.igids_for(person_id=person)
        if igids is None:
            return None
        if len(igids) == 1:
            out.append(Member(person=person, account=Account(id=next(iter(igids)))))
        elif igids:
            log.warning("social roster: a member holds %d igids and is not polled", len(igids))
    return tuple(out)
