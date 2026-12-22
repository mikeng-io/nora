"""Ports recognition shares between people and media: who has been told."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol


class RecognitionNotice(Protocol):
    """Whether the [notice](docs/design/media/recognition.md) has reached a person."""

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        """The units the person, under any of `person_ids`, was told in, each with the earliest
        time. Raises when it cannot be read: unknown is never "not told"."""
        ...


class NoticeNotWired:
    """Where the notice is not built, nobody has been told anywhere."""

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        return {}
