"""What changed in the statements standing on one resource of a person's management reach,
newest first, by the rule that shows a statement
(`docs/design/identity/access.md#reading-access`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from nora.domain.api import Caller
from nora.domain.managed import Outcome, complete, unavailable
from nora.domain.managed_ports import StatementChange, StatementReads, TopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import (
    ShownSource,
    read_reach,
    readable_actions,
    shown_source,
    still_held,
)


@dataclass(frozen=True)
class ChangesPage:
    changes: tuple[tuple[StatementChange, ShownSource], ...]
    more: bool


async def list_changes(
    caller: Caller, resource: str, *, before: datetime | None, skip: int, limit: int,
    topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    services: Mapping[str, frozenset[str]],
) -> tuple[Outcome, ChangesPage | None]:
    """One page of the changes on `resource` itself. None when complete: a resource outside
    reach, one whose statements the caller may not read, or one where nothing changed."""
    outcome, reach = await read_reach(caller, topology=topology, authority=authority)
    if reach is None:
        return outcome, None
    asked = reach.find(resource)
    actions = frozenset() if asked is None else readable_actions(asked, reach)
    if asked is None or not actions:
        return complete(), None
    found = await reads.changes_on(
        asked.address, actions, before=before, skip=skip, limit=limit + 1)
    if not await still_held(reach, authority=authority):
        return unavailable("reach-changed"), None
    if not found:
        return complete(), None
    return complete(), ChangesPage(
        tuple((change, shown_source(change.statement.source, reach, services))
              for change in found[:limit]),
        more=len(found) > limit,
    )
