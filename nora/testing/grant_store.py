"""In-memory `GrantStore` test double that evaluates through `access_contract.evaluate`."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from nora.domain.access_contract import (
    Question,
    ResourceAddress,
    ResourceKind,
    ResourceRegistry,
    Statement,
    authored,
    evaluate,
    refusal,
    resolve_question,
)
from nora.domain.access_contract import (
    Verdict as ContractVerdict,
)
from nora.domain.managed import (
    CheckResult,
    Outcome,
    allowed,
    check_denied,
    check_unavailable,
    complete,
    denied,
    unavailable,
)

_CONTAINMENT_KINDS: frozenset[tuple[ResourceKind, ResourceKind]] = frozenset(
    {
        (ResourceKind.UNIT, ResourceKind.WORKSPACE),
        (ResourceKind.SPACE, ResourceKind.UNIT),
        (ResourceKind.GROUP_ROOM, ResourceKind.UNIT),
        (ResourceKind.GROUP_ROOM, ResourceKind.SPACE),
    }
)


class FakeGrantStore:
    """Contract-bound in-memory `GrantStore` with switchable outages and write tracking."""

    def __init__(self) -> None:
        self._statements: frozenset[Statement] = frozenset()
        self._containment: frozenset[tuple[ResourceAddress, ResourceAddress]] = frozenset()
        self.down: bool = False
        self.write_count: int = 0
        self.foreign_present: bool = False

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        if not questions:
            return ()
        results: list[CheckResult] = []
        for question in questions:
            if resolve_question(question, registry) is None:
                results.append(check_denied())
                continue
            if self.down:
                results.append(check_unavailable("store-down"))
                continue
            verdict = evaluate(question, self._statements, registry)
            results.append(allowed() if verdict is ContractVerdict.ALLOWED else check_denied())
        return tuple(results)

    async def rebuild(
        self,
        registry: ResourceRegistry,
        statements: Iterable[Statement],
    ) -> Outcome:
        held_statements = tuple(statements)
        for statement in held_statements:
            reason = refusal(statement, registry)
            if reason is not None:
                return denied(reason.value)
        if self.down:
            return unavailable("store-down")
        desired_containment = frozenset(
            (resource.address, resource.parent)
            for resource in registry.registered()
            if resource.address.kind is not ResourceKind.DIRECT_ROOM
            and resource.parent is not None
            and (resource.address.kind, resource.parent.kind) in _CONTAINMENT_KINDS
            and registry.lookup(resource.parent) is not None
        )
        desired_statements = frozenset(
            Statement(
                subject=statement.subject,
                action=statement.action,
                resource=statement.resource,
                effect=statement.effect,
                source=authored(),
            )
            for statement in held_statements
            if (held := registry.lookup(statement.resource)) is not None and not held.retired
        )
        if (
            not self.foreign_present
            and desired_containment == self._containment
            and desired_statements == self._statements
        ):
            return complete()
        self._containment = desired_containment
        self._statements = desired_statements
        self.foreign_present = False
        self.write_count += 1
        return complete()
