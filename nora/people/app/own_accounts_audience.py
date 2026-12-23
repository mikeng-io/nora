"""Who is told that somebody's own accounts or open links changed: that person and nobody else.
Whoever merely sees them is not told, since a notice would say that there is a link."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.changes import Change, ChangeView


@dataclass(frozen=True)
class OwnAccountsView:
    """One person's own accounts and links: always theirs, so nothing is lost or gained."""

    person_id: str

    def sees(self, change: Change) -> bool:
        """Whether the change names this person."""
        return change.scope == (self.person_id,)

    def lost_since(self, earlier: ChangeView) -> bool:
        """Whether the earlier view was another person's."""
        return earlier != self

    def gained_since(self, earlier: ChangeView) -> bool:
        """Whether the earlier view was another person's."""
        return earlier != self


class OwnAccountsAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for `accounts` and `links`."""

    async def reach(self, person_id: str) -> OwnAccountsView:
        return OwnAccountsView(person_id)
