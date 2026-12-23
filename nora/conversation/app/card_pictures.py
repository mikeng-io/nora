"""Read use case for a picture of a card (`GET /v1/files/blobs/{key}`): for the holder of the
portal room the card's line was said in, while that line shows the card."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from nora.conversation.app.direct_transcript import TextScreen, shown_card
from nora.conversation.domain.direct_transcript import DirectAccess, TranscriptRows
from nora.documents import sniff_raster
from nora.domain.api import Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.cards import decode_card_key
from nora.domain.managed import Verdict
from nora.domain.management import Scope as AccessScope
from nora.domain.management import ScopeKind as AccessScopeKind
from nora.domain.transcript_history import RecordHit

log = logging.getLogger("nora.conversation.card_pictures")

_SOURCE = "conversation.card_pictures"
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)


@dataclass(frozen=True)
class CardPicture:
    media_type: str
    blob: CheckedBlob


def _now_utc() -> datetime:
    return datetime.now(UTC)


class _NotVisible(Exception):  # noqa: N818 — becomes the `nothing_found` answer
    """Not the viewer's to see, or not there: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Access could not be decided, or there is no store to read the bytes from."""


class CardPictureReads:
    """Open a picture of a card in the viewer's own portal room."""

    def __init__(
        self, *, access: DirectAccess, primary_unit: Callable[[], str | None],
        rows: TranscriptRows, screen: TextScreen, blobs: CheckedBlobs | None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._access = access
        self._primary_unit = primary_unit
        self._rows = rows
        self._screen = screen
        self._blobs = blobs
        self._clock = clock

    async def _named(self, viewer: str, row_id: int, sha256: str,
                     judged: RecordHit | None = None) -> RecordHit:
        """The viewer's line `row_id`, naming `sha256`; as it was `judged` it is not rescreened."""
        unit = self._primary_unit()
        if unit is None:
            raise _NotVisible
        result = await self._access.check(
            scope=AccessScope(AccessScopeKind.UNIT, unit), person_id=viewer, permit="direct")
        if result.verdict is Verdict.DENIED:
            raise _NotVisible
        if result.verdict is not Verdict.ALLOWED:
            raise _Unsettled
        owners = frozenset({viewer, *await self._access.former_persons(viewer)})
        hits = await self._rows.direct_lines(
            owners, frozenset({row_id}), as_of_ms=int(self._clock().timestamp() * 1000))
        for hit in hits:
            if hit == judged:
                return hit
            card = (await asyncio.to_thread(shown_card, hit, self._screen)
                    if hit.row.id == row_id else None)
            if card is not None and sha256 in card.media:
                return hit
        raise _NotVisible

    async def _open(self, viewer: str, token: str) -> CardPicture:
        key = decode_card_key(token)
        if key is None:
            raise _NotVisible
        line = await self._named(viewer, *key)
        if self._blobs is None:
            raise _Unsettled
        blob = await self._blobs.open(key=key[1])
        media_type = sniff_raster(blob.head) if blob is not None else None
        if blob is None or media_type is None:
            raise _NotVisible
        # Asked again: checking the bytes takes time in which access or the line may go.
        await self._named(viewer, *key, judged=line)
        return CardPicture(media_type, blob)

    async def open(self, viewer: str, token: str) -> Read[CardPicture]:
        observed_at = self._clock()
        try:
            picture = await self._open(viewer, token)
        except _NotVisible:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log the viewer or the key
            log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,),
                        complete=False)
        return Read(outcome=ReadOutcome.OK, payload=picture, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE)
