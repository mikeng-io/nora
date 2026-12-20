"""The grant store port: evaluates access questions and rebuilds the store from statements."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol, runtime_checkable

from nora.domain.access_contract import Question, ResourceRegistry, Statement
from nora.domain.managed import CheckResult, Outcome


@runtime_checkable
class GrantStore(Protocol):
    """Evaluates the access contract and holds the statements in force with containment."""

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        """One `CheckResult` per question, in order, for any number of questions."""
        ...

    async def rebuild(
        self,
        registry: ResourceRegistry,
        statements: Iterable[Statement],
    ) -> Outcome:
        """Make the store hold exactly `registry`'s containment and `statements` in force.

        Callers run this inside `BindingStore.mutation()`, from reading the statement record
        through the read-back, so two publishes never overlap in any process."""
        ...
