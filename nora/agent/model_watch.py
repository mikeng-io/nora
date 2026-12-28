"""Tells `ModelAnswers` how one turn's calls to the model went."""

from __future__ import annotations

import asyncio
from collections.abc import Hashable
from typing import Any, Literal

from strands.hooks import AfterModelCallEvent, BeforeModelCallEvent, HookProvider, HookRegistry
from strands.types.exceptions import ContextWindowOverflowException

from nora.domain.model_answers import ModelAnswers, Refusal
from nora.domain.turn_deadline import seconds_left

#: A request turned down for what is in it. One person's words must not tell everybody of an outage.
_ABOUT_THE_REQUEST = frozenset({400, 413, 422})
#: A key that is not taken, and an account without money.
_ABOUT_THE_KEY = frozenset({401, 402})
#: The same by name. 400: Google's invalid key (google/api/error_reason.proto), Alibaba's arrears
#: (Model Studio, Error code). 429: money used up at OpenAI (Error codes) and Anthropic (Errors).
#: xAI's code for a wrong key, and Anthropic's at a limit one set oneself, fit any bad request.
_ABOUT_THE_ACCOUNT = frozenset({
    "API_KEY_INVALID", "Arrearage", "credit_balance_exhausted", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
    "organization_usage_limit_exceeded", "enforced_spend_limit_reached"})
#: A 403 is about the key, unless it names the one model, as OpenAI and Alibaba do, or what was
#: written: OpenRouter then has one of these fields. A country that is not served, and what others
#: turn down for its words, have no name, so a 403 is believed only of two messages.
_ABOUT_THE_MODEL = frozenset({
    "model_not_found", "Model.AccessDenied", "AccessDenied", "access_denied"})
_ABOUT_THE_WORDS = frozenset({"flagged_input", "patterns"})


class ModelWatch(HookProvider):
    """The calls of one turn, for `message`. Registered after the guard, whose veto is no call."""

    def __init__(self, answers: ModelAnswers, message: Hashable = None) -> None:
        self._answers, self._message = answers, message
        self._waiting = False
        self._sent_at = 0.0
        self._ever_answered = False
        #: When the first of the calls that failed was sent, and when it failed.
        self._failure: tuple[float, float] | None = None
        self._refusal: Refusal | None = None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self._before)
        registry.add_callback(AfterModelCallEvent, self._after)

    def _before(self, event: BeforeModelCallEvent) -> None:
        self._waiting = not event.cancel
        if self._waiting:
            self._sent_at = self._answers.asks()

    def _after(self, event: AfterModelCallEvent) -> None:
        if not self._waiting:
            return
        self._waiting = False
        if event.stop_response is not None:
            self._ever_answered, self._failure = True, None
            self._answers.answered()
            return
        self._answers.went_wrong(self._sent_at)
        said = _turned_down(event.exception)
        if said == "request":
            self._failure = None
            return
        self._refusal = said
        if self._failure is None:
            self._failure = self._sent_at, self._answers.clock()

    def unanswered(self, error: BaseException) -> None:
        """The turn ended with `error` and the person has no answer: note it if the model is why."""
        if isinstance(error, asyncio.CancelledError):
            if seconds_left() != 0:  # stopped from outside, not out of time
                return
            if self._waiting and not self._ever_answered:
                self._failure, self._refusal = (self._sent_at, self._answers.clock()), None
        if self._failure is not None:
            sent, at = self._failure
            self._answers.failed(at, self._refusal, sent=sent, message=self._message)


def _turned_down(error: BaseException | None) -> Refusal | Literal["request"] | None:
    """What the provider turned down; None where it said nothing."""
    if isinstance(error, ContextWindowOverflowException):
        return "request"
    if not hasattr(error, "status_code"):  # Strands puts its own error around a 429
        error = getattr(error, "__cause__", None)
    status, names = getattr(error, "status_code", None), _codes(getattr(error, "body", None))
    if status in _ABOUT_THE_KEY or names & _ABOUT_THE_ACCOUNT:
        return "key"
    if status in _ABOUT_THE_REQUEST or (status == 403 and names & _ABOUT_THE_WORDS):
        return "request"
    if status == 403 and not names & _ABOUT_THE_MODEL:
        return "perhaps_key"
    return None if status is None else "other"


def _codes(body: Any) -> set[str]:
    """What a refusal is named by, in any of the shapes they come in. Its words are not read."""
    if isinstance(body, list):  # Google wraps its one error in a list
        return set().union(*map(_codes, body))
    if not isinstance(body, dict):
        return set()
    details, more = body.get("details"), body.get("metadata")
    named = [body.get("code"), *(more if isinstance(more, dict) else ())]
    if isinstance(details, dict):
        named.append(details.get("error_code"))
    elif isinstance(details, list):
        named += [one.get("reason") for one in details if isinstance(one, dict)]
    return {name for name in named if isinstance(name, str)} | _codes(body.get("error"))
