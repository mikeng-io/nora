"""Who is told that something in `management` changed: whoever sees a person, that person alone,
or whoever holds a management action on a resource."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from nora.domain.api import Caller, CallerKind
from nora.domain.changes import Change, ChangeView
from nora.domain.managed_ports import TopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import read_reach
from nora.people.app.people_in_reach import PeopleInReach

log = logging.getLogger("nora.people.change_audiences")


@dataclass(frozen=True)
class ReachView:
    """What one person reaches at one moment: `told` are the scopes whose changes they hear of,
    and `held` is what they gain or lose."""

    told: frozenset[str]
    held: frozenset[tuple[str, str]] = frozenset()

    def sees(self, change: Change) -> bool:
        """Whether this person may be told that `change` happened."""
        return change.scope[0] in self.told

    def lost_since(self, earlier: ChangeView) -> bool:
        """Whether something held earlier is gone."""
        return not isinstance(earlier, ReachView) or bool(earlier.held - self.held)

    def gained_since(self, earlier: ChangeView) -> bool:
        """Whether something is held that was not."""
        return not isinstance(earlier, ReachView) or bool(self.held - earlier.held)


class PeopleChangeAudience:
    """`identities` and `rooms`: told of a person to whoever sees them. A room, or somebody in a
    room, that is no longer seen is a loss of both."""

    def __init__(self, people: PeopleInReach) -> None:
        self._people = people

    async def reach(self, person_id: str) -> ReachView | None:
        seen = await self._people.seen_by(person_id)
        if seen is None:
            return None
        return ReachView(
            told=frozenset(person for _, person in seen.places) | {person_id},
            held=seen.places | {(room, "") for room in seen.rooms})


class OwnChangeAudience:
    """What a person alone reads: told to them alone."""

    async def reach(self, person_id: str) -> ReachView | None:
        return ReachView(told=frozenset({person_id}))


class ManagedChangeAudience:
    """What is read within a management reach: told to whoever holds an action on the resource."""

    def __init__(self, *, topology: TopologySource, authority: AuthorityService) -> None:
        self._topology = topology
        self._authority = authority

    async def reach(self, person_id: str) -> ReachView | None:
        try:
            _, reach = await read_reach(
                Caller(CallerKind.PERSON, person_id), topology=self._topology,
                authority=self._authority)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging resource keys
            log.error("management reach unavailable: %s", type(exc).__name__)
            return None
        if reach is None:
            return None
        return ReachView(
            told=frozenset(item.id for item in reach.resources),
            held=frozenset(
                (item.id, action.value) for item in reach.resources for action in item.actions))
