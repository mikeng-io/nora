"""Adapt file-policy reads to the shared access contract."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from nora.domain.access_contract import (
    Action,
    Identity,
    Question,
    ResourceAddress,
    ResourceRegistry,
    Statement,
    Verdict,
    evaluate,
)
from nora.domain.managed import (
    CheckResult,
    allowed,
    check_denied,
    split_room_scope_id,
    unknown_scope,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import room_address, unit_address, workspace_address

if TYPE_CHECKING:
    from nora.policy import Policy


def file_verdict(
    registry: ResourceRegistry, statements: Iterable[Statement], question: Question,
) -> Verdict:
    return evaluate(question, statements, registry)


def check_file_scope(
    policy: Policy, scope: Scope, person_id: str | None, permit: str, *, suspended: bool = False,
) -> CheckResult:
    if scope.kind is ScopeKind.ROOM:
        platform, conversation_id = split_room_scope_id(scope.id)
        return policy.check_room(platform, conversation_id, person_id, permit, suspended=suspended)
    resource = (
        unit_address(scope.id) if scope.kind is ScopeKind.UNIT else workspace_address(scope.id)
    )
    return _check_question(policy, resource, person_id, permit, suspended=suspended)


def check_file_room(
    policy: Policy, platform: str, conversation_id: str, person_id: str | None,
    permit: str, *, suspended: bool = False,
) -> CheckResult:
    convo = policy.conversation(platform, conversation_id)
    if convo is None:
        return unknown_scope("scope-not-in-topology")
    resource = room_address(platform, convo.primary_id or min(convo.ids, default=""))
    return _check_question(policy, resource, person_id, permit, suspended=suspended)


def check_file_direct(policy: Policy, person_id: str, *, suspended: bool) -> bool:
    primary = policy.registry.primary_unit()
    return primary is not None and _check_question(
        policy, primary, person_id, Action.DIRECT.value, suspended=suspended,
    ).allowed


def _check_question(
    policy: Policy, resource: ResourceAddress, person_id: str | None, permit: str, *,
    suspended: bool,
) -> CheckResult:
    try:
        action = Action(permit)
        sender = Identity(person_id) if person_id is not None else None
    except ValueError:
        return check_denied()
    question = Question(sender, suspended, action, resource)
    verdict = file_verdict(policy.registry, policy.statements, question)
    return allowed() if verdict is Verdict.ALLOWED else check_denied()
