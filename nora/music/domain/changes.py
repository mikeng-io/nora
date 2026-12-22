"""Who is told that a group's music changed: a member of its unit, whose units one answer gave."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeView


@dataclass(frozen=True)
class UnitsView:
    """The units one person is a member of, as one answer gave them."""

    units: frozenset[str]

    def sees(self, change: Change) -> bool:
        """Only a music change in a unit this person is in."""
        return (change.contract is ContractName.MUSIC and len(change.scope) == 1
                and change.scope[0] in self.units)

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, UnitsView) or not earlier.units <= self.units

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, UnitsView) and not self.units <= earlier.units
