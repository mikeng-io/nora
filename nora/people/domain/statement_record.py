"""The statement record port: holds every access statement with its sources and
persists subject-wide narrowing blocks until a publish completes."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from nora.domain.access_contract import Action, ResourceAddress, Statement, Subject
from nora.domain.managed import Outcome


@runtime_checkable
class StatementRecord(Protocol):
    """Durable record of access statements with sources and narrowing blocks
    held until a completed `GrantStore.rebuild` clears them."""

    async def all_statements(self) -> tuple[Statement, ...]:
        """Every held statement with its source, in deterministic order."""
        ...

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        narrow: Iterable[Subject] = (),
        operation_id: str,
    ) -> Outcome:
        """Apply `release` and `add` in one transaction, telling whoever may read what really
        changed, and block each subject of `narrow` of whom something did: a change that finds
        nothing to change blocks nobody. Repeating the same change is harmless."""
        ...

    async def tell_in_force(self, resource: ResourceAddress, actions: Iterable[Action]) -> None:
        """Tell whoever may read them that statements of `actions` on `resource` came in force."""
        ...

    async def blocked_subjects(self) -> frozenset[Subject]:
        """Subjects whose narrowing has not yet completed publishing (`ANYONE` blocks all)."""
        ...

    async def clear_blocks(self) -> Outcome:
        """Clear standing narrowing blocks after a publish completes."""
        ...
