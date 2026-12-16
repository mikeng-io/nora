"""Small shared types used by Nora's graph debrief stage."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from opentelemetry.util.types import AttributeValue


@dataclass(frozen=True)
class Completion:
    """A raw completion and its finish reason, kept together for safe parsing."""

    content: str
    finish_reason: str


class ModelClient(Protocol):
    """One text completion supplied by the composition root."""

    @property
    def model(self) -> str: ...

    async def complete(
        self, *, system: str, prompt: str,
        trace_attributes: Mapping[str, AttributeValue] | None = None,
    ) -> Completion: ...


class ObjectiveSource(Protocol):
    """Read an objective body by name, freshly on every call."""

    def objective_body(self, name: str) -> str: ...
