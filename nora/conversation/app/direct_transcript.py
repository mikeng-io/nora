"""Read use case for `GET /v1/graph/messages`: the signed-in person's direct room with Nora."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from nora.agent.egress import mask_coordinates
from nora.conversation.domain.direct_transcript import (
    DirectScope,
    DirectScopeSource,
    TranscriptRows,
)
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.managed_ports import BindingStore
from nora.domain.media import blobs_from_media_json
from nora.domain.models import DeliveryStatus
from nora.domain.transcript_history import RecordHit, RecordQuery

log = logging.getLogger("nora.conversation.direct_transcript")

DEFAULT_READ_TIMEOUT_SECONDS = 5.0

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "graph.messages"
_ORDER = "said_at desc,id"
_EARLIEST_MS = -(2**63)
_MAX_MS = 2**62

TextScreen = Callable[[str], str | None]


@dataclass(frozen=True)
class Attachment:
    """A file held for a line: its content key and type, never its bytes or its name."""

    key: str
    media_type: str


@dataclass(frozen=True)
class ShownMessage:
    """One line of the viewer's direct room, shaped for release on Nora's v1 API."""

    id: str
    text: str | None
    said_at: datetime
    said_by: Literal["nora", "person"]
    person_id: str | None
    platform: str
    attachments: tuple[Attachment, ...]


@dataclass(frozen=True)
class _Place:
    ts: int
    row_id: int


class _NotVisible(Exception):  # noqa: N818 — becomes the `nothing_found` answer
    """The viewer holds no admitted direct room."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """The scope changed during the read, a row is not the viewer's or Nora's, or the walk
    cannot advance."""


def _ms(raw: object) -> int:
    if type(raw) is not int or not -_MAX_MS <= raw <= _MAX_MS:
        raise InvalidCursorError("invalid message cursor")
    return raw


def encode_message_cursor(place: _Place) -> str:
    """Encode a place in the walk: the last row read, by time and id."""
    return encode_cursor({"v": 1, "t": place.ts, "id": place.row_id})


def decode_message_cursor(token: str) -> _Place:
    """Decode an opaque message cursor into its place in a walk or raise."""
    data = decode_cursor(token)
    if set(data) != {"v", "t", "id"} or type(data["v"]) is not int or data["v"] != 1:
        raise InvalidCursorError("invalid message cursor")
    place = _Place(ts=_ms(data["t"]), row_id=_ms(data["id"]))
    if place.row_id < 1:
        raise InvalidCursorError("invalid message cursor")
    return place


def _now_utc() -> datetime:
    return datetime.now(UTC)


class DirectTranscriptReads:
    """Page one person's direct room, every account of theirs as one transcript, newest first."""

    def __init__(
        self,
        *,
        scope: DirectScopeSource,
        rows: TranscriptRows,
        bindings: BindingStore,
        screen: TextScreen,
        clock: Callable[[], datetime] = _now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._scope = scope
        self._rows = rows
        self._bindings = bindings
        self._screen = screen
        self._clock = clock
        self._read_timeout = read_timeout

    async def _direct(self, viewer: str) -> DirectScope:
        scope = await self._scope(viewer)
        if scope is None:
            raise _NotVisible
        return scope

    async def _authors_are_viewer(self, viewer: str, hits: list[RecordHit]) -> None:
        # A direct room holds only its person and Nora. An unresolved author may be a previous
        # holder of the address, and is never presumed to be the viewer.
        for raw in {h.row.person_id for h in hits if not h.row.is_nora}:
            if raw is None:
                raise _Unsettled
            if raw != viewer and await self._bindings.canonical_person(raw) != viewer:
                raise _Unsettled

    def _shown(self, viewer: str, hit: RecordHit) -> ShownMessage | None:
        row = hit.row
        # Nora's line is shown once it was delivered; a pending or uncertain send is not yet said.
        if hit.deleted or (row.is_nora and row.delivery_status is not DeliveryStatus.SENT):
            return None
        text = mask_coordinates(row.body) if row.body else None
        if text is not None and self._screen(text):
            return None
        attachments = tuple(
            Attachment(key=blob.sha256, media_type=blob.media_type)
            for blob in blobs_from_media_json(row.media_json)
        )
        if text is None and not attachments:
            return None
        return ShownMessage(
            id=str(row.id),
            text=text,
            said_at=datetime.fromtimestamp(row.ts / 1000, tz=UTC),
            said_by="nora" if row.is_nora else "person",
            person_id=None if row.is_nora else viewer,
            platform=hit.platform,
            attachments=attachments,
        )

    async def list_messages(
        self, viewer: str, *, cursor: str | None = None, limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Read[Page[ShownMessage]]:
        """Return the next `limit` lines older than `cursor`. Every page reads the room as it
        is now, so an edit or an unsend is current; the cursor's place keeps the walk stable."""
        place = decode_message_cursor(cursor) if cursor is not None else None
        observed_at = self._clock()

        async def _work() -> Page[ShownMessage]:
            scope = await self._direct(viewer)
            as_of = int(observed_at.timestamp() * 1000)
            end = min(place.ts, as_of) + 1 if place else as_of + 1
            # Same-millisecond rows the last page already released come back first; the slack
            # leaves room for them before this page's own rows.
            hits, more, _ = await self._rows.context_rows(
                RecordQuery(scope.rooms, _EARLIEST_MS, end, limit=limit + MAX_PAGE_LIMIT),
                as_of_ms=as_of, unit=scope.unit, wake_rooms=scope.aliases, direct=True,
            )
            older = sorted(
                (h for h in hits
                 if place is None or (h.row.ts, h.row.id) < (place.ts, place.row_id)),
                key=lambda h: (h.row.ts, h.row.id), reverse=True,
            )
            taken = older[:limit]
            has_more = more or len(older) > limit
            if has_more and not taken:
                raise _Unsettled
            await self._authors_are_viewer(viewer, taken)
            if await self._direct(viewer) != scope:
                raise _Unsettled
            last = taken[-1].row if taken else None
            return Page(
                items=tuple(s for h in taken if (s := self._shown(viewer, h)) is not None),
                order=_ORDER,
                next_cursor=(encode_message_cursor(_Place(last.ts, last.id))
                             if has_more and last is not None else None),
                complete=not has_more,
            )

        try:
            payload = await asyncio.wait_for(_work(), timeout=self._read_timeout)
        except _NotVisible:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE,
            )
        except Exception as exc:  # noqa: BLE001 — fail closed; never log viewer, room or text
            log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False,
            )
        return Read(
            outcome=ReadOutcome.OK, payload=payload, observed_at=observed_at,
            source=_SOURCE, scope=_SELF_SCOPE,
        )
