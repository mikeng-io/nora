"""The grant store port: evaluates access questions and rebuilds the store from statements."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol, runtime_checkable

from nora.domain.access_contract import (
    Action,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    ResourceRegistry,
    Statement,
)
from nora.domain.managed import CheckResult, Outcome, check_unavailable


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


class _BootProbeRegistry:
    """Minimal single-workspace registry so `GrantStore.ask` reaches Keto at startup."""

    _WS = ResourceAddress(ResourceKind.WORKSPACE, "boot-probe")
    _ENTRY = RegisteredResource(_WS, None)

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None:
        return self._ENTRY if address == self._WS else None

    def registered(self) -> tuple[RegisteredResource, ...]:
        return (self._ENTRY,)

    def primary_unit(self) -> ResourceAddress | None:
        return None

    def workspaces(self) -> frozenset[ResourceAddress]:
        return frozenset({self._WS})

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None:
        return None


async def probe_grant_store(grants: GrantStore) -> CheckResult:
    """Probe the grant store listener with one batch check on a synthetic workspace."""
    registry = _BootProbeRegistry()
    question = Question(
        sender=Identity("boot-probe"),
        suspended=False,
        action=Action.MANAGE_MEMBERS,
        resource=registry._WS,
    )
    answers = await grants.ask((question,), registry)
    return answers[0] if answers else check_unavailable("empty-probe")
