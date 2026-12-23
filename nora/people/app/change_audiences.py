"""Who is told that something in `management` changed: what a person alone reads, that person."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.changes import Change, ChangeView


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


class OwnChangeAudience:
    """What a person alone reads: told to them alone."""

    async def reach(self, person_id: str) -> ReachView | None:
        return ReachView(told=frozenset({person_id}))
