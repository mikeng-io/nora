"""Who is told that something in `management` changed."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.changes import Change, ChangeView


@dataclass(frozen=True)
class ReachView:
    """What one person is told of at one moment: `told` are the scopes whose changes they hear."""

    told: frozenset[str]

    def sees(self, change: Change) -> bool:
        """Whether this person may be told that `change` happened."""
        return change.scope[0] in self.told

    def lost_since(self, earlier: ChangeView) -> bool:
        """Whether something reached earlier is gone."""
        return not isinstance(earlier, ReachView) or bool(earlier.told - self.told)

    def gained_since(self, earlier: ChangeView) -> bool:
        """Whether something is reached that was not."""
        return not isinstance(earlier, ReachView) or bool(self.told - earlier.told)


class OwnChangeAudience:
    """What a person alone reads: told to them alone."""

    async def reach(self, person_id: str) -> ReachView | None:
        return ReachView(told=frozenset({person_id}))
