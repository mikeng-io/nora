"""Typed inputs shared by context occasions. No rendered strings or store access."""

from __future__ import annotations

from dataclasses import dataclass

from nora.domain.models import PersonRef, TranscriptRow
from nora.domain.presence import PresenceFix
from nora.domain.self_presence import KnownRoom


@dataclass(frozen=True)
class MembersView:
    room: str
    people: tuple[PersonRef, ...] = ()
    unavailable: bool = False
    unnamed: int = 0
    binding: str = ""
    last_seen: tuple[tuple[str, PresenceFix], ...] | None = ()


@dataclass(frozen=True)
class RoomLine:
    room: KnownRoom
    last_ms: int | None = None
    activity_unavailable: bool = False


@dataclass(frozen=True)
class TranscriptLine:
    row: TranscriptRow
    room: str
    item: str | None = None
    platform: str = ""
    conversation_id: str = ""
