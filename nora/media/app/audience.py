"""Who is told that a person's own references changed: that person, and nobody else."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.changes import Change, ChangeView


@dataclass(frozen=True)
class OwnReferencesView:
    person_id: str

    def sees(self, change: Change) -> bool:
        return change.scope == (self.person_id,)

    def lost_since(self, earlier: ChangeView) -> bool:
        return self != earlier

    def gained_since(self, earlier: ChangeView) -> bool:
        return False


class ReferenceChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience`; it asks nobody, so it always answers."""

    async def reach(self, person_id: str) -> OwnReferencesView:
        return OwnReferencesView(person_id)
