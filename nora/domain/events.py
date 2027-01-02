"""Typed inputs to an unprompted turn.

An event binds its destination and authority to the input and situation
header the turn will assemble. Header builders live in the domain.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TypeAlias
from zoneinfo import ZoneInfo

from nora.domain.lineage import Lineage
from nora.domain.media import MediaBlob
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import OutboundAttachment
from nora.domain.reminders import Reminder


@dataclass(frozen=True)
class Event:
    """A person_id of None means the turn runs on nobody's behalf. Defer the header until the
    turn knows the resolved person and instant.
    """

    kind: str
    platform: str
    conversation_id: str
    conversation_type: str
    person_id: str | None
    body: str
    header: Callable[[PersonRef | None, datetime], str]
    speaker: str = ""
    # Seed delivery only with verified document URLs so a model cannot mint links.
    document_urls: tuple[str, ...] = ()
    # Links code attaches to the turn's message itself (`LinkCarry.attach`): a finished job's
    # result URL (a video clip whose bytes could not be fetched), which the model is told about
    # and never has to copy.
    attached_urls: tuple[str, ...] = ()
    # Media code attaches to the turn's message itself (`LinkCarry.carry_media`): a finished
    # video clip's bytes, already kept in the library (`media_blobs` names its custody handle,
    # so the message row records it as Nora-held). The model is told it is attached.
    attachments: tuple[OutboundAttachment, ...] = ()
    media_blobs: tuple[MediaBlob, ...] = ()
    # The brief's intent (`tell`/`ask`, nora.domain.cognition_remind.INTENTS) when the occasion has
    # one; None otherwise. The Deliverer records it on every message the turn sends, so the
    # Rollup knows whether the send expected an answer.
    intent: str | None = None
    # The occasion grants the graph's intention write.
    commit_intentions: bool = False
    # What it brings along was made from this, before the turn looked who is in the room.
    sources: tuple[Lineage, ...] = ()


EventFactory: TypeAlias = Callable[[Sequence[Reminder], ZoneInfo], Event]


def as_message(occasion: Event, ref: PersonRef | None) -> NormalizedMessage:
    """Falsy sender_id and timestamp block reactions. Keep voice false for deferred text."""
    return NormalizedMessage(
        platform=occasion.platform, conversation_id=occasion.conversation_id,
        conversation_type=occasion.conversation_type, sender_id="",
        sender_name=ref.name if ref is not None else occasion.speaker,
        # 0, not None, because the field is int.
        timestamp=0, body=occasion.body, raw={},
    )
