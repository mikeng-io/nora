"""The grant store port: answers access questions."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from nora.domain.access_contract import Question, ResourceRegistry
from nora.domain.managed import CheckResult


@runtime_checkable
class GrantStore(Protocol):
    """Evaluates the access contract over the statements that stand."""

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        """One `CheckResult` per question, in order, for any number of questions."""
        ...
