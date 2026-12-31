"""The statement record port: holds every access statement with its sources."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from nora.domain.access_contract import Statement
from nora.domain.managed import Outcome


@runtime_checkable
class StatementRecord(Protocol):
    """Durable record of access statements. What stands in it is in force."""

    async def all_statements(self) -> tuple[Statement, ...]:
        """Every held statement with its source, in deterministic order."""
        ...

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        operation_id: str,
    ) -> Outcome:
        """Apply `release` and `add` in one transaction, telling whoever may read them what really
        changed. Repeating the same change is harmless."""
        ...
