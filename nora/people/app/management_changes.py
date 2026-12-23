"""What changed in the statements standing within a person's management reach, on one resource
or on it and what lies below, newest first, by the rule that shows a statement
(`docs/design/identity/access.md#reading-access`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from nora.domain.access_contract import Subject
from nora.domain.api import Caller
from nora.domain.managed import Outcome, complete, unavailable
from nora.domain.managed_ports import (
    StatementChange,
    StatementReads,
    SubjectsAsked,
    TopologySource,
)
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import (
    ShownSource,
    below,
    read_reach,
    readable_actions,
    shown_source,
    still_held,
)


@dataclass(frozen=True)
class ShownChange:
    """A change with the id of the resource its statement stands on."""

    change: StatementChange
    resource: str
    source: ShownSource


@dataclass(frozen=True)
class ChangesPage:
    changes: tuple[ShownChange, ...]
    more: bool
    #: Whether a space within the scope could not be listed, so a room of it may be missing.
    partial: bool = False


async def list_changes(
    caller: Caller, resource: str, *, deep: bool, person: Subject | None,
    before: datetime | None, skip: int, limit: int, topology: TopologySource,
    authority: AuthorityService, reads: StatementReads, services: Mapping[str, frozenset[str]],
) -> tuple[Outcome, ChangesPage | None]:
    """One page of the changes on `resource`, and when `deep` on what lies below it. None when
    complete: a resource outside reach, no statement there the caller may read, or no change
    in a scope wholly listed."""
    outcome, reach = await read_reach(caller, topology=topology, authority=authority)
    if reach is None:
        return outcome, None
    top = reach.find(resource)
    if top is None:
        return complete(), None
    scope = below(top, reach) if deep else (top,)
    readable = {place.address: readable_actions(place, reach) for place in scope}
    places = {address: actions for address, actions in readable.items() if actions}
    partial = deep and any(not place.listed for place in scope)
    found = await reads.changes_of(
        SubjectsAsked(places=places, person=person), before=before, skip=skip, limit=limit + 1,
    ) if places else ()
    if not await still_held(reach, authority=authority):
        return unavailable("reach-changed"), None
    if not found and not partial:
        return complete(), None
    ids = {place.address: place.id for place in scope}
    return complete(), ChangesPage(
        tuple(ShownChange(change, ids[change.statement.resource],
                          shown_source(change.statement.source, reach, services))
              for change in found[:limit]),
        more=len(found) > limit, partial=partial,
    )
