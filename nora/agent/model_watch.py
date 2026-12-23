"""Tells `ModelAnswers` how one turn's calls to the model went."""

from __future__ import annotations

import asyncio
from typing import Any

from strands.hooks import AfterModelCallEvent, BeforeModelCallEvent, HookProvider, HookRegistry
from strands.types.exceptions import ContextWindowOverflowException

from nora.domain.model_answers import ModelAnswers
from nora.domain.turn_deadline import seconds_left

#: A request turned down for what is in it. One person's words must not tell everybody of an outage.
_ABOUT_THE_REQUEST = frozenset({400, 413, 422})


class ModelWatch(HookProvider):
    """One turn's calls. Registered after the guard, whose veto is no call."""

    def __init__(self, answers: ModelAnswers) -> None:
        self._answers = answers
        self._asked_at = answers.clock()
        self._waiting = False
        self._ever_answered = False
        self._failed_at: float | None = None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._before)
        registry.add_callback(AfterModelCallEvent, self._after)

    def _before(self, event: BeforeModelCallEvent) -> None:
        self._waiting = not event.cancel

    def _after(self, event: AfterModelCallEvent) -> None:
        if not self._waiting:
            return
        self._waiting = False
        if event.stop_response is not None:
            self._ever_answered, self._failed_at = True, None
            self._answers.answered()
        elif _about_the_request(event.exception):
            self._failed_at = None
        elif self._failed_at is None:
            self._failed_at = self._answers.clock()

    def unanswered(self, error: BaseException) -> None:
        """The turn ended with `error` and the person has no answer: note it if the model is why."""
        if isinstance(error, asyncio.CancelledError):
            if seconds_left() != 0:  # stopped from outside, not out of time
                return
            if self._waiting and not self._ever_answered:
                self._failed_at = self._answers.clock()
        if self._failed_at is not None:
            self._answers.failed(asked_at=self._asked_at, failed_at=self._failed_at)


def _about_the_request(error: Exception | None) -> bool:
    return (isinstance(error, ContextWindowOverflowException)
            or getattr(error, "status_code", None) in _ABOUT_THE_REQUEST)
