"""The port to a speech model: one that hears sound and answers in sound by itself. A call host
speaks to the model through this alone, so another model can take its place."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class Tool:
    """Something the model may ask for; `parameters` is a JSON schema."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PersonSpeaking:
    """The person began or stopped speaking."""

    on: bool


@dataclass(frozen=True, slots=True)
class PersonSaid:
    """More words of what the person is saying, as the model reads the sound."""

    words: str


@dataclass(frozen=True, slots=True)
class NoraSaid:
    """More words of what she is saying."""

    words: str


@dataclass(frozen=True, slots=True)
class NoraSound:
    """More of her sound: 16 bits a sample, one channel, the low byte first, 24,000 a second."""

    sound: bytes


@dataclass(frozen=True, slots=True)
class Interrupted:
    """The person spoke over her: what she has not said yet is not said."""


@dataclass(frozen=True, slots=True)
class ToolAsked:
    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolsDropped:
    """Answers to these are not wanted any more."""

    ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TurnOver:
    """She has given all of what she says for now."""


@dataclass(frozen=True, slots=True)
class Used:
    """What the last answer cost, in the model's own units by kind."""

    units: Mapping[str, int]


SpeechEvent = (
    PersonSpeaking | PersonSaid | NoraSaid | NoraSound | Interrupted | ToolAsked | ToolsDropped
    | TurnOver | Used)


class SpeechUnavailableError(RuntimeError):
    """The model cannot be reached, or its line was lost."""


class SpeechLine(Protocol):
    """One open line. A method raises `SpeechUnavailableError` once the line is gone."""

    def events(self) -> AsyncIterator[SpeechEvent]:
        """Everything the model tells, in order; ends when the line does."""
        ...

    async def hear(self, sound: bytes) -> None:
        """Sound of the person: as hers, but 16,000 samples a second."""
        ...

    async def see(self, jpeg: bytes) -> None: ...

    async def tell(self, text: str, *, answer: bool) -> None:
        """Something nobody said aloud. With `answer` she speaks of it now; without, she knows it
        when she next speaks. Told while she speaks, it would cut her off."""
        ...

    async def give(self, asked: ToolAsked, answer: str) -> None:
        """What a tool answered."""
        ...


class SpeechModel(Protocol):
    def connect(
        self, instructions: str, tools: Sequence[Tool],
    ) -> AbstractAsyncContextManager[SpeechLine]:
        """Open a line that is ready to talk, or raise `SpeechUnavailableError`."""
        ...
