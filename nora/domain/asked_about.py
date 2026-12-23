"""What a portal message was asked about: the reference it carries, and what stood behind it when
the turn ran (docs/design/web/chat.md «Asking about what is on screen»)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

AboutKind = Literal["thread", "person", "place", "document", "row"]


@dataclass(frozen=True, slots=True)
class AboutReference:
    """What the person had open, by the id the API gives it; never trusted before it resolves."""

    kind: AboutKind
    id: str


@dataclass(frozen=True, slots=True)
class AskedAbout:
    """What a reference names, as its person may see it in their portal room now."""

    #: Its sentence, its words or its title; None for a row that has no words of its own.
    text: str | None
    #: Its current row in the graph, which anchors the pass; None for what is not one.
    graph_id: str | None = None
    #: When it was said, recorded or last changed.
    at: datetime | None = None
    #: Who said it: a person's id or `nora`.
    by: str | None = None
    #: What sort of row it is, and where a matter stands.
    form: str | None = None
    state: str | None = None
    #: When the next delivery of a matter still open is due.
    due_at: datetime | None = None


class AboutNames(Protocol):
    """What each reference is called, as `viewer` may see it now. One that cannot be told to them
    is absent, whatever the reason; a read that fails raises."""

    async def __call__(
        self, viewer: str, about: frozenset[AboutReference],
    ) -> Mapping[AboutReference, str]: ...


class AboutReader(Protocol):
    """What a reference names, for a turn in `viewer`'s portal room `room`: None when they may not
    see it, the room may not show it, or it is gone. A read that fails raises."""

    async def __call__(
        self, viewer: str, room: str, about: AboutReference,
    ) -> AskedAbout | None: ...


_NAME_CHARS = 160


def short_name(text: str) -> str | None:
    """`text` as a name: one line, cut short; None when it says nothing."""
    line = " ".join(text.split())
    return (line if len(line) <= _NAME_CHARS else line[:_NAME_CHARS - 1].rstrip() + "…") or None
