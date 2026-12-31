"""A portal turn's tools read its person's room by owner, as its prompt does."""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from nora.domain.cards import card_words, read_card
from nora.domain.external_files import render_file_links
from nora.domain.lineage import PORTAL
from nora.domain.media import TranscriptKind
from nora.domain.models import DeliveryStatus, TagContext, TranscriptRow
from nora.domain.ports import RecordStore
from nora.domain.prompt import one_line
from nora.domain.spoken import call_mark, spoken_state
from nora.memory import remember_answered, remember_in_portal

#: How much of a card a later turn reads back.
_CARD_CHARS = 800


async def portal_owners(access: Any, conversation_id: str) -> frozenset[str]:
    """The person's canonical id and each former one: whose lines their portal room holds."""
    person = await access.canonical_person(conversation_id) or conversation_id
    return frozenset({person, *await access.former_persons(person)})


def as_heard(row: TranscriptRow) -> TranscriptRow:
    """A line of a live call says that it is one, and where it broke off: a reading of sound may
    hold a wrong word, and what follows a cut was never said."""
    if (mark := call_mark(row.raw_json)) is None or not row.body:
        return row
    broken = " [cut off]" if spoken_state(row.raw_json) == "cut_off" else ""
    return replace(row, body=f"{mark} {one_line(row.body)}{broken}")


def with_card(row: TranscriptRow) -> TranscriptRow:
    """Her line with the start of what its card said after her words, so an answer that picks
    something off the card has a subject, or a spoken line as it was heard. Any other is as it
    was."""
    if spoken_state(row.raw_json) is not None:
        return as_heard(row)
    if not row.is_nora or not row.body or not row.raw_json or '"card"' not in row.raw_json:
        return row
    card = read_card(row.raw_json)
    said = "" if card is None else render_file_links(" / ".join(card_words(card.spec)))
    if not said:
        return row
    cut = said if len(said) <= _CARD_CHARS else said[:_CARD_CHARS] + "…"
    return replace(row, body=f"{render_file_links(row.body)}\n[card: {cut}]")


def keep_in_portal(rows: Iterable[TranscriptRow]) -> None:
    """Note every line this portal pass was shown, Nora's own too and what stands with one: her
    card, what a file holds. Another room hears none of it as written."""
    for row in rows:
        remember_in_portal(row.body or "")
        remember_in_portal(row.about or "")


def note_prompt(ctx: TagContext) -> None:
    """Note what this portal turn's prompt shows, and Nora's last sent line before the message it
    answers: the person has read that line, with its card, and may agree to its words."""
    keep_in_portal(filter(None, (*ctx.transcript, ctx.quoted)))
    if ctx.asked_about is not None:
        remember_in_portal(ctx.asked_about.text or "")
    hers = [row for row in ctx.transcript
            if row.is_nora and row.delivery_status is DeliveryStatus.SENT
            and row.ts < ctx.message.timestamp]
    remember_answered(max(hers, key=lambda row: (row.ts, row.id)).body if hers else None)


def _kept(rows: list[TranscriptRow]) -> list[TranscriptRow]:
    keep_in_portal(rows)
    return rows


class PortalRoomRecords:
    """The record store for a portal turn: its own room's windows read by owner, the rest as is."""

    def __init__(
        self, store: RecordStore, history: Any, access: Any, conversation_id: str,
    ) -> None:
        self._store, self._history = store, history
        self._access, self._conversation_id = access, conversation_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def recent(
        self, *, conversation_id: str, limit: int, as_of_ms: int | None = None,
        kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        if conversation_id != self._conversation_id:
            return _kept(await self._store.recent(
                conversation_id=conversation_id, limit=limit, as_of_ms=as_of_ms, kind=kind))
        return await self._window(limit, None, as_of_ms, kind)

    async def recent_before(
        self, *, conversation_id: str, before_ts: int, limit: int, as_of_ms: int | None = None,
        kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        if conversation_id != self._conversation_id:
            return _kept(await self._store.recent_before(
                conversation_id=conversation_id, before_ts=before_ts, limit=limit,
                as_of_ms=as_of_ms, kind=kind))
        return await self._window(limit, before_ts, as_of_ms, kind)

    async def media_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        if (platform, conversation_id) != (PORTAL, self._conversation_id):
            return await self._store.media_rows(
                platform=platform, conversation_id=conversation_id, since_ts=since_ts,
                limit=limit, as_of_ms=as_of_ms)
        # ponytail: her own files count towards `limit`; a query of its own past a thousand.
        rows = await self._window(limit, None, as_of_ms, "media")
        return [row for row in reversed(rows) if row.ts >= since_ts and not row.is_nora]

    async def external_file_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        if (platform, conversation_id) != (PORTAL, self._conversation_id):
            return await self._store.external_file_rows(
                platform=platform, conversation_id=conversation_id, since_ts=since_ts,
                limit=limit, as_of_ms=as_of_ms)
        rows = await self._window(limit, None, as_of_ms, "all")
        return [row for row in reversed(rows)
                if row.ts >= since_ts and not row.is_nora and row.external_files_json]

    async def _window(
        self, limit: int, before_ts: int | None, as_of_ms: int | None, kind: TranscriptKind,
    ) -> list[TranscriptRow]:
        """Raises when it cannot be read: a failed read, never an empty room."""
        if self._history is None:
            raise LookupError("portal lines unwired")
        now_ms = as_of_ms if as_of_ms is not None else int(time.time() * 1000)
        try:
            owners = await portal_owners(self._access, self._conversation_id)
            hits, _, _ = await self._history.direct_rows(
                owners, portal=True, end_ms=now_ms + 1 if before_ts is None else before_ts,
                as_of_ms=now_ms, limit=limit, kind=kind)
        except Exception as error:  # noqa: BLE001 — the type alone: a message can name the person
            raise LookupError(f"portal lines unread ({type(error).__name__})") from None
        return _kept([with_card(hit.row) for hit in hits])
