"""One question to the access store for everything that is decided at one moment.

An open page is told of changes in many collections, each with its own rule for who may be told.
Within `one_question` the first of those rules to ask puts the questions of all of them, and every
rule is answered from that. Nothing is kept past the block, so every check asks anew: whatever
happened before a check began is in its answer."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from nora.domain.access_contract import MANAGEMENT_ACTIONS, Action
from nora.domain.managed import AccessQuestion, CheckResult
from nora.domain.managed_ports import TopologySource
from nora.domain.management import ScopeKind

Ask = Callable[[Sequence[AccessQuestion]], Awaitable[tuple[CheckResult, ...]]]


async def _everything(person: str, topology: TopologySource) -> tuple[AccessQuestion, ...]:
    """What the rules ask about one person: every place's view and management, who else may look
    into a room, and `direct` on a unit."""
    questions: list[AccessQuestion] = []
    for scope in await topology.scopes():
        actions = [Action.VIEW, *sorted(MANAGEMENT_ACTIONS, key=lambda action: action.value)]
        if scope.kind is ScopeKind.UNIT:
            actions.append(Action.DIRECT)
        questions += [AccessQuestion(scope, person, action) for action in actions]
        if scope.kind is ScopeKind.ROOM:
            questions.append(AccessQuestion(scope, None, Action.VIEW))
    return tuple(questions)


class OneQuestion:
    """The answers given within one block."""

    def __init__(self) -> None:
        self._given: dict[AccessQuestion, CheckResult] | None = None
        self._asking = asyncio.Lock()

    async def answer(
        self, questions: Sequence[AccessQuestion], topology: TopologySource, ask: Ask,
    ) -> tuple[CheckResult, ...]:
        """What was answered already, and an answer of its own for whatever was not foreseen."""
        async with self._asking:
            if self._given is None:
                self._given = await self._first(questions, topology, ask)
            given = self._given
            left = tuple(dict.fromkeys(item for item in questions if item not in given))
            if left:
                given.update(zip(left, await ask(left), strict=True))
        return tuple(given[item] for item in questions)

    @staticmethod
    async def _first(
        questions: Sequence[AccessQuestion], topology: TopologySource, ask: Ask,
    ) -> dict[AccessQuestion, CheckResult]:
        person = next((item.person_id for item in questions if item.person_id is not None), None)
        if person is None:
            return {}
        try:
            foreseen = await _everything(person, topology)
        except Exception:  # noqa: BLE001 — places that cannot be listed cost only who needs them all
            return {}
        together = tuple(dict.fromkeys((*questions, *foreseen)))
        return dict(zip(together, await ask(together), strict=True))


_TOGETHER: ContextVar[OneQuestion | None] = ContextVar("nora_one_question", default=None)


def asked_together() -> OneQuestion | None:
    """The block this call runs in, tasks started within it included; None outside of one."""
    return _TOGETHER.get()


@contextmanager
def one_question() -> Iterator[None]:
    """Whatever asks for access in here, or in a task started in here, shares one question."""
    token = _TOGETHER.set(OneQuestion())
    try:
        yield
    finally:
        _TOGETHER.reset(token)
