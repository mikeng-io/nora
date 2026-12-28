"""Whether the model she answers people with does answer, as her own calls tell it
(docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import time
from collections.abc import Callable, Hashable
from typing import Literal

#: How long an answer may be missing after a failure; she tries again meanwhile. Shorter than the
#: silence after which the last good reading lapses (`nora.app.status_api`).
PATIENCE_SECONDS = 180.0


#: `refused`: the provider turned the key or the account away. `not_asked`: no call has been
#: answered or gone wrong yet. `unknown`: only the latter, and not for `PATIENCE_SECONDS` yet or
#: for what was in the request.
ModelState = Literal["up", "down", "refused", "no_model", "not_asked", "unknown"]
#: What a provider turned down when it gave no answer: her key or account, `perhaps_key` where it
#: may be something else too, or neither.
Refusal = Literal["key", "perhaps_key", "other"]


class ModelAnswers:
    """What is known of the model in this process. `has_model`: whether one is chosen. `key` names
    the key she asks with, never its value: another name is another key, None is no key."""

    def __init__(
        self, clock: Callable[[], float] = time.time, *, has_model: bool = True,
        key: Callable[[], str | None] = lambda: "",
    ) -> None:
        self.clock, self._has_model, self._key = clock, has_model, key
        self._asks_with: str | None = None
        self._counts_from = 0.0
        self._forget()

    def _forget(self) -> None:
        self._went_wrong = False
        self._answered_at: float | None = None
        self._failed_at: float | None = None
        self._refusal: Refusal | None = None
        self._turned_down: Hashable = None
        self._turned_down_two = False

    def _has_key(self) -> bool:
        """Whether she has one now. Only another one ends what was known of the last."""
        key = self._key()
        if key is None:
            return False
        if self._asks_with not in (None, key):
            self._forget()
            self._counts_from = self.clock()
        self._asks_with = key
        return True

    def asks(self) -> float:
        """A call is sent now, with the key she has now: when, for what becomes of it."""
        self._has_key()
        return self.clock()

    def answered(self) -> None:
        self._has_key()
        self._forget()
        self._answered_at = self._counts_from = self.clock()

    def _counts(self, sent: float) -> bool:
        """Whether a call sent then says anything of now: not with an answer or a new key since."""
        return self._has_key() and sent >= self._counts_from

    def went_wrong(self, sent: float) -> None:
        """A call ended without an answer. Alone it is no outage, but something was asked."""
        if self._counts(sent):
            self._went_wrong = True

    def failed(
        self, at: float, refusal: Refusal | None = None, *, sent: float | None = None,
        message: Hashable = None,
    ) -> None:
        """The turn of `message` ended without an answer, its model failing first at `at`, in a
        call that was `sent` then. Turns run side by side. Without `refusal` nothing came back at
        all, and what the provider said last still stands."""
        if not self._counts(at if sent is None else sent):
            return
        self._failed_at = at if self._failed_at is None else min(at, self._failed_at)
        self._refusal = refusal or self._refusal
        if refusal == "perhaps_key":
            # One message, however often it is tried, may be turned down for its words.
            self._turned_down_two |= self._turned_down not in (None, message)
            self._turned_down = message

    def known(self) -> tuple[ModelState, float | None] | None:
        """How it is, and if it is down since when. None while what was last known still stands:
        after an answer, until a failure is `PATIENCE_SECONDS` old. A key that was turned away is
        told at once, for trying again does not mend it."""
        if not self._has_model:
            return "no_model", None
        if not self._has_key():
            return "down", None
        if self._failed_at is not None:
            lasting = self.clock() - self._failed_at >= PATIENCE_SECONDS
            if self._refusal == "key" or (
                    lasting and self._refusal == "perhaps_key" and self._turned_down_two):
                return "refused", self._failed_at
            if lasting:
                return "down", self._failed_at
            return ("unknown", None) if self._answered_at is None else None
        if self._answered_at is not None:
            return "up", None
        return ("unknown" if self._went_wrong else "not_asked"), None
