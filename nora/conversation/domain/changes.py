"""Who is told that a line of a person's direct room changed: that person, and nobody else."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeView


@dataclass(frozen=True)
class OwnLinesView:
    """The ids whose direct lines a person may be told of: their own and their former ones, or
    none while they are not allowed `direct`."""

    owners: frozenset[str]

    def sees(self, change: Change) -> bool:
        """Only a graph change whose one scope part is one of these ids."""
        return (change.contract is ContractName.GRAPH and len(change.scope) == 1
                and change.scope[0] in self.owners)

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, OwnLinesView) or not earlier.owners <= self.owners

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, OwnLinesView) and not self.owners <= earlier.owners


@dataclass(frozen=True)
class OwnDevicesView:
    """A person's own notified devices, which nothing takes from them but their own change."""

    person_id: str

    def sees(self, change: Change) -> bool:
        """Only a change of this person's own devices."""
        return change.contract is ContractName.MANAGEMENT and change.scope == (self.person_id,)

    def lost_since(self, earlier: ChangeView) -> bool:
        return earlier != self

    def gained_since(self, _earlier: ChangeView) -> bool:
        return False
