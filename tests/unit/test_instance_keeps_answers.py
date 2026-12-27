"""The instance answers as the workspaces did, for a registry shaped like the live one.

`instance_before.json` is what release 8.0.43 answered (its own evaluator and its own Keto, which
agreed), with the entries it had published. It guards the change of the top level alone and goes
with the class `Workspace` in `deploy/ory/keto/namespaces.ts`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from nora.domain.access_contract import (
    ANYONE,
    INSTANCE_ACTIONS,
    Action,
    Effect,
    Identity,
    Question,
    ResourceAddress,
    ResourceKind,
    Statement,
    Verdict,
    authored,
    derived_from,
    evaluate,
    refusal,
)
from nora.domain.resource_registry import INSTANCE, PolicyRegistry, room_address
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import load_policy
from tests.unit.test_registry_keeps_policy_answers import PEOPLE, live_channels, write_policy_shape

BEFORE: Mapping[str, Any] = json.loads(
    Path(__file__).with_name("instance_before.json").read_text(encoding="utf-8"))
SENDERS = (*PEOPLE, "person-d", "admin", "stranger", None)


@dataclass(frozen=True)
class Shape:
    """The registry and statements after the change, and what was allowed before it."""

    registry: PolicyRegistry
    statements: frozenset[Statement]
    questions: tuple[Question, ...]
    allowed: frozenset[Question]
    asked: int


def _statement(row: list[Any]) -> Statement:
    who, action, kind, key, effect, source = row
    platform, _, cid = key.partition("/")
    place = (INSTANCE if kind == "workspace"  # as `0225_instance` moves it
             else room_address(platform, unquote(cid)) if kind == "group_room"
             else ResourceAddress(ResourceKind(kind), key))
    return Statement(
        ANYONE if who is None else Identity(who), Action(action), place, Effect(effect),
        authored() if source == "authored" else derived_from(source))


def shape_after(name: str, tmp: Path) -> Shape:
    held = BEFORE[name]
    path = tmp / "policy.toml"
    write_policy_shape(path, workspaces=held["workspaces"])
    path.write_text('[admin]\npersons = ["admin"]\n' + path.read_text())
    policy = load_policy(path, channels=StaticChannelDirectory(live_channels(), threads={}))
    places = dict.fromkeys((
        *(held.address for held in policy.registry.registered()),
        *(ResourceAddress(ResourceKind.DIRECT_ROOM, who) for who in ("person-a", "stranger"))))
    questions = tuple(
        Question(None if who is None else Identity(who), False, action, place)
        for who in SENDERS for action in Action for place in places)
    tops = sorted({f"workspace:{name}" for name in held["workspaces"].values()})

    def before(question: Question) -> bool:
        who = "anyone" if question.sender is None else question.sender.id
        spelled = (tops if question.resource == INSTANCE
                   else [f"{question.resource.kind.value}:{question.resource.key}"])
        answers = {f"{who} {question.action.value} {place}" in held["allowed"]
                   for place in spelled}
        assert len(answers) == 1, "the workspaces answered differently"
        return answers.pop()

    return Shape(
        policy.registry, policy.statements | {_statement(row) for row in held["given"]},
        questions, frozenset(question for question in questions if before(question)),
        held["asked"])


@pytest.mark.parametrize("name", sorted(BEFORE))
def test_every_question_has_the_answer_it_had(name: str, tmp_path: Path) -> None:
    shape = shape_after(name, tmp_path)
    assert all(refusal(held, shape.registry) is None for held in shape.statements)
    # Every question that could be asked before is asked: the workspaces are one place now.
    fewer = (len(set(BEFORE[name]["workspaces"].values())) - 1) * len(SENDERS) * 6
    assert len([q for q in shape.questions if q.action not in INSTANCE_ACTIONS]) == (
        shape.asked - fewer)
    assert len(shape.allowed) > 100
    differ = [
        question for question in shape.questions
        if (evaluate(question, shape.statements, shape.registry) is Verdict.ALLOWED)
        is not (question in shape.allowed)]
    assert differ == []
