"""A draft: the exact words Nora proposes to say in a named room for somebody, kept until they
approve them. An approval is used once and sends those words unchanged; a change is a new draft."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

#: The most characters a draft holds, so that it leaves as one message on every platform.
DRAFT_MAX_CHARS = 1800
#: How long a draft waits for its approval, and how long an approval waits for a room Nora can
#: speak in before nothing is sent.
WAITS_FOR = timedelta(hours=24)
SENDS_WITHIN = timedelta(minutes=10)
#: After this long a send that never said how it ended is taken as uncertain.
SEND_LOST_AFTER = timedelta(minutes=5)
#: How long an ended draft stays to be read.
KEPT_FOR = timedelta(days=30)

#: `approved` is being sent; `uncertain` may have been said, and is never sent again.
DraftState = Literal["waiting", "approved", "sent", "lapsed", "refused", "uncertain"]
#: Why a draft lapsed (`expired`, `replaced` by a newer one, or its words were `said` there
#: another way) or was refused, with nothing sent: the asker may not speak there, a guard found
#: words Nora may not say, or no room was reached.
DraftReason = Literal["expired", "replaced", "said", "not_allowed", "guard", "unreachable"]
StoredState = Literal["waiting", "approved", "sending", "sent", "lapsed", "refused", "uncertain"]


@dataclass(frozen=True, slots=True)
class DraftRoom:
    """A room by its platform and primary conversation id; never shown."""

    platform: str
    conversation_id: str


@dataclass(frozen=True, slots=True)
class NewDraft:
    """What a draft is made of: who asked and the name it is said under, where they asked, the
    room it is for and the words."""

    asker: str
    said_as: str
    source: DraftRoom
    room: DraftRoom
    text: str
    message: int | None = None
    #: What Nora had looked up for the words, as a record stores its sources.
    sources: Any = None


@dataclass(frozen=True, slots=True)
class Draft:
    """One stored draft. Its words, room and name never change."""

    id: UUID
    asker: str
    said_as: str
    source: DraftRoom
    room: DraftRoom
    text: str
    made_at: datetime
    open_until: datetime
    state: StoredState
    reason: DraftReason | None = None
    approval_id: UUID | None = None
    approved_at: datetime | None = None
    claimed_at: datetime | None = None
    settled_at: datetime | None = None
    #: The asker's message it was asked for in; one that is forgotten takes a waiting draft along.
    message: int | None = None
    #: As `NewDraft.sources`; None is not known.
    sources: Any = None


def same_words(one: str, other: str) -> bool:
    """Whether two texts say the same, apart from how they are spaced."""
    return one.split() == other.split()


def standing(draft: Draft, now: datetime) -> tuple[DraftState, DraftReason | None]:
    """How a draft stands at `now`. What time alone ended reads as ended before anything
    writes it down."""
    if draft.state == "waiting" and draft.open_until <= now:
        return "lapsed", "expired"
    if draft.state == "approved" and draft.approved_at and draft.approved_at + SENDS_WITHIN <= now:
        return "refused", "unreachable"
    if draft.state == "sending":
        lost = draft.claimed_at is None or draft.claimed_at + SEND_LOST_AFTER <= now
        return ("uncertain" if lost else "approved"), None
    return draft.state, draft.reason


class Drafts(Protocol):
    """The stored drafts, as the public door reads and approves them."""

    async def page(
        self, askers: frozenset[str], *, before: tuple[datetime, UUID] | None, limit: int,
        within: frozenset[tuple[str, str]] | None = None,
    ) -> tuple[Draft, ...]:
        """At most `limit` drafts of `askers`, newest first, after the place `before`; with
        `within`, only those asked for in one of these rooms and to be said in one."""
        ...

    async def find(self, askers: frozenset[str], draft_id: UUID) -> Draft | None:
        """The draft of one of `askers`, or None."""
        ...

    async def approved_by(self, askers: frozenset[str], approval_id: UUID) -> Draft | None:
        """The draft one of `askers` approved with this operation, or None."""
        ...

    async def approve(
        self, askers: frozenset[str], draft_id: UUID, *, approval_id: UUID, now: datetime,
    ) -> Draft | None:
        """Approve a draft that is still waiting, once; None when it is not."""
        ...
