"""The recognition notice: who has been told, and the attempts that told them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from nora.domain.models import DeliveryStatus


class RecognitionNotice(Protocol):
    """Whether the [notice](docs/design/media/recognition.md) has reached a person."""

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        """The units the person, under any of `person_ids`, was told in, each with the earliest
        time. Raises when it cannot be read: unknown is never "not told"."""
        ...


@dataclass(frozen=True)
class NoticeAttempt:
    """One notice about to be sent to one room, with the people who could view it just before."""

    id: UUID
    unit: str
    platform: str
    conversation_id: str
    viewers: tuple[str, ...]
    read_at: datetime

    @property
    def tag_id(self) -> str:
        """The stable identity its outbound message carries."""
        return f"recognition-notice-{self.id}"


@dataclass(frozen=True)
class NoticeEvidence:
    """What is known of one open attempt: the outbound line it was stored as, None if it never
    was, and the bridge's own record of sending that line, None where the bridge has none."""

    message_id: int | None
    ledger: str | None = None
    ledger_at: datetime | None = None


NoticeOutcome = Literal["told", "not_sent", "open"]


def notice_outcome(
    evidence: NoticeEvidence, *, delivery: DeliveryStatus | None, ledgered: bool,
) -> NoticeOutcome:
    """Settle an attempt by proof; anything unproved stays open. `delivery` is the send's answer
    in this process. `ledgered`: the bridge records every send before making it, and has had
    time to, so having no record proves it never left."""
    if evidence.ledger == "confirmed" or delivery is DeliveryStatus.SENT:
        return "told"
    if evidence.message_id is None or evidence.ledger == "rejected":
        return "not_sent"
    if evidence.ledger is None and (delivery is DeliveryStatus.FAILED or ledgered):
        return "not_sent"
    return "open"
