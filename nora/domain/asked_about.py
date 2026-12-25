"""What a portal message was asked about: the reference it carries, and what stood behind it when
the turn ran (docs/design/web/chat.md «Asking about what is on screen»)."""

from __future__ import annotations

import json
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


def read_about(raw_json: str | None) -> AboutReference | None:
    """What a person's portal line was asked about, as it was sent; None when it names nothing."""
    raw = json.loads(raw_json) if raw_json else {}
    held = raw.get("about") if isinstance(raw, dict) else None
    return AboutReference(held["kind"], held["id"]) if isinstance(held, dict) else None


#: Why nothing is shown of a reference: it could not be read; or it is gone, or not to be shown
#: here, which are never told apart.
AboutMissing = Literal["unread", "not_shown"]


@dataclass(frozen=True, slots=True)
class AskedAbout:
    """What a reference names, as its person may see it in their portal room now."""

    #: Its sentence, its words, its title or its name; None for a row that has no words of its own.
    text: str | None = None
    #: Set when it did not resolve, and then nothing else is.
    missing: AboutMissing | None = None
    #: Its current row in the graph, which anchors the pass; None for what is not one.
    graph_id: str | None = None
    #: When it was said, recorded or last changed.
    at: datetime | None = None
    #: Who said or made it, and whom a matter is owed to: a person's id or `nora`.
    by: str | None = None
    owed_to: str | None = None
    #: Whom a belief is about, by id.
    subjects: tuple[str, ...] = ()
    #: What sort of row it is, and where a matter stands.
    form: str | None = None
    state: str | None = None
    #: When the next delivery of a matter still open is due.
    due_at: datetime | None = None


class AboutNamesPartlyReadError(LookupError):
    """The names of one kind could not be read; `found` holds those of the others."""

    def __init__(self, found: Mapping[AboutReference, str]) -> None:
        super().__init__("some names could not be read")
        self.found = found


class AboutNames(Protocol):
    """What each reference is called, as `viewer` may see it now, and with `room` only what that
    portal room may show too. One not told to them, or left unsettled by a bound, is absent; a read
    that fails raises, `AboutNamesPartlyReadError` where other kinds were read."""

    async def __call__(
        self, viewer: str, about: frozenset[AboutReference], room: str | None = None,
    ) -> Mapping[AboutReference, str]: ...


class AboutReader(Protocol):
    """What a reference names, for a turn in `viewer`'s portal room `room`: None when they may not
    see it, the room may not show it, or it is gone. A read that fails raises."""

    async def __call__(
        self, viewer: str, room: str, about: AboutReference,
    ) -> AskedAbout | None: ...


@dataclass(frozen=True, slots=True)
class AboutReads:
    """What a turn asks: what its own message is about, and what earlier lines were."""

    read: AboutReader
    names: AboutNames


_NAME_CHARS = 160


def short_name(text: str) -> str | None:
    """`text` as a name: one line, cut short; None when it says nothing."""
    line = " ".join(text.split())
    return (line if len(line) <= _NAME_CHARS else line[:_NAME_CHARS - 1].rstrip() + "…") or None
