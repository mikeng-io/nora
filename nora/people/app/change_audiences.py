"""Who is told that something in `management` changed (`nora.domain.changes.MANAGEMENT_TOLD`):
whoever sees a person or may view a room, that person alone, or whoever may read such a statement
on a resource."""

from __future__ import annotations

import logging
from collections.abc import Hashable
from dataclasses import dataclass

from nora.domain.api import Caller, CallerKind
from nora.domain.changes import Change, ChangeView
from nora.domain.managed_ports import TopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import read_reach, readable_actions
from nora.people.app.people_in_reach import PeopleInReach

log = logging.getLogger("nora.people.change_audiences")


@dataclass(frozen=True)
class ReachView:
    """What one person reaches at one moment: `told` are the scopes whose changes they hear of,
    `held` is what they gain or lose, and `shown` is how it reads, such as a name: another
    reading of what is still held is a change of content."""

    told: frozenset[tuple[str, ...]]
    held: frozenset[tuple[str, ...]] = frozenset()
    shown: frozenset[Hashable] = frozenset()

    def sees(self, change: Change) -> bool:
        """Whether this person may be told that `change` happened."""
        return change.scope in self.told

    def lost_since(self, earlier: ChangeView) -> bool:
        """Whether something held earlier is gone."""
        return not isinstance(earlier, ReachView) or bool(earlier.held - self.held)

    def gained_since(self, earlier: ChangeView) -> bool:
        """Whether something is held that was not, or reads otherwise."""
        return (not isinstance(earlier, ReachView) or bool(self.held - earlier.held)
                or self.shown != earlier.shown)


class ManagedView(ReachView):
    """`told` holds each place managed, and each action whose statements may be read there."""

    def sees(self, change: Change) -> bool:
        """Whether a statement of one of the changed actions there is theirs to read; without
        actions, whether they manage the place, and then of the place itself alone."""
        place, actions = change.scope[:2], change.scope[2:]
        if not actions:
            return change.collections == ("resources",) and place in self.told
        return any((*place, action) in self.told for action in actions)


class PeopleChangeAudience:
    """`identities` and `rooms`: a person is told of to whoever sees them, a room to whoever may
    view it. A room, or somebody in a room, that is no longer seen is a loss of both; a new name
    of either is told of as well, wherever it was changed."""

    def __init__(self, people: PeopleInReach) -> None:
        self._people = people

    async def reach(self, person_id: str) -> ReachView | None:
        seen = await self._people.seen_by(person_id)
        if seen is None:
            return None
        people = frozenset(person for _, person in seen.places) | {person_id}
        return ReachView(
            told=frozenset({*(("person", person) for person in people),
                            *(("room", room) for room in seen.rooms)}),
            held=seen.places | {(room, "") for room in seen.rooms},
            shown=frozenset({*seen.rooms.items(),
                             *((person.id, person.name) for person in seen.people.values())}))


class OwnChangeAudience:
    """What a person alone reads: told to them alone. Whoever merely sees them is not told, since
    a notice would say that there is something."""

    async def reach(self, person_id: str) -> ReachView | None:
        return ReachView(told=frozenset({(person_id,)}))


class ManagedChangeAudience:
    """What is read within a management reach: a statement is told of to whoever may read it
    there, the place itself to whoever holds an action on it."""

    def __init__(self, *, topology: TopologySource, authority: AuthorityService) -> None:
        self._topology = topology
        self._authority = authority

    async def reach(self, person_id: str) -> ManagedView | None:
        try:
            _, reach = await read_reach(
                Caller(CallerKind.PERSON, person_id), topology=self._topology,
                authority=self._authority)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging resource keys
            log.error("management reach unavailable: %s", type(exc).__name__)
            return None
        if reach is None:
            return None
        told: set[tuple[str, ...]] = set()
        held: set[tuple[str, ...]] = set()
        for item in reach.resources:
            place = (item.address.kind.value, item.address.key)
            told |= {place, *((*place, action.value) for action in readable_actions(item, reach))}
            held |= {(*place, action.value, "held") for action in item.actions}
        return ManagedView(told=frozenset(told), held=frozenset(held | told),
                           shown=frozenset(reach.resources))
