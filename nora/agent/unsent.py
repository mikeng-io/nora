"""The words of a `message_send` that was answered without sending them, because of its card. They
go out alone at the end of the turn unless a later send took their place."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class _Held:
    step: int
    send: Callable[[], Awaitable[dict]]
    #: False for a heads-up, which leaves the answer owed.
    answers: bool


class UnsentWords:
    """One turn's. A step is one answer of the model: calls of the same step were written before
    she knew how any of them ended, so none of them takes another's place."""

    def __init__(self) -> None:
        self._step = 0
        self._held: dict[str, _Held] = {}
        self._said: set[tuple[int, str]] = set()

    def next_step(self) -> None:
        self._step += 1

    def keep(self, text: str, send: Callable[[], Awaitable[dict]], *, answers: bool) -> None:
        self._held[text] = _Held(self._step, send, answers)

    def drop(self, text: str) -> None:
        """These words are on their way."""
        self._held.pop(text, None)

    def said(self, text: str) -> None:
        """These words arrived: another call of the same step has not to say them again."""
        self._said.add((self._step, text))

    def answered(self) -> None:
        """An answer reached the room: it stands for what an earlier step left unsent."""
        self._held = {t: h for t, h in self._held.items() if h.step >= self._step}

    @property
    def held(self) -> bool:
        return bool(self._held)

    async def send(self) -> bool | None:
        """Send what the latest step left, each text once. Whether an answer was among what
        arrived; None when nothing arrived."""
        held = [h for text, h in self._held.items() if (h.step, text) not in self._said]
        self._held = {}
        latest = max((h.step for h in held), default=0)
        arrived = [h.answers for h in held if h.step == latest
                   and (await h.send()).get("status") in ("ok", "held_for_review")]
        return any(arrived) if arrived else None
