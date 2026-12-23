"""Read use case for the bytes of a direct line's file (`GET /v1/files/blobs/{key}`): for the
holder of the room the line was said in, and as whole as the line itself is still shown."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from nora.conversation.app.audience import holds_direct
from nora.conversation.app.direct_transcript import TextScreen, shown_files, shown_text
from nora.conversation.domain.direct_transcript import DirectAccess, TranscriptRows
from nora.conversation.domain.line_files import decode_file_key
from nora.domain.api import Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.computer_exports import (
    EXPORT_MEDIA_TYPES,
    OPAQUE,
    is_inline,
    sniff_export_head,
)

log = logging.getLogger("nora.conversation.line_files")

_SOURCE = "conversation.blobs"
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_TEXTS = frozenset({"text/plain", "text/csv", "text/markdown", "application/json"})
_NOT_IN_A_NAME = re.compile(r"[^A-Za-z0-9._-]+")

#: Every type a line's file is sent as.
LINE_MEDIA_TYPES: tuple[str, ...] = tuple(
    kind for kind in (*EXPORT_MEDIA_TYPES, "audio/webm") if kind != "image/svg+xml")


@dataclass(frozen=True)
class LineFile:
    """One checked file, as the type its bytes prove, and whether a browser may show it."""

    media_type: str
    blob: CheckedBlob
    filename: str
    inline: bool


def _served(head: bytes, recorded: str) -> str:
    """The type to send: what the beginning proves, the recorded one where it can only refine
    that, else a file of no type at all."""
    proved = sniff_export_head(head)
    if proved in ("video/webm", "video/mp4") and recorded == proved.replace("video/", "audio/"):
        return recorded
    if head[4:8] == b"ftyp" and recorded.startswith("image/"):
        return OPAQUE  # a still picture in a film's container, which few browsers show
    return proved or (recorded if recorded in _TEXTS else OPAQUE)


def _saved_as(name: str | None) -> str:
    """A plain ASCII name to save it under; the real one is in the line."""
    return _NOT_IN_A_NAME.sub("_", name or "")[-120:].strip("._-") or "file"


def _now_utc() -> datetime:
    return datetime.now(UTC)


class _NotVisible(Exception):  # noqa: N818 — becomes the `nothing_found` answer
    """The line is not the viewer's to see, or it does not exist: one answer for both."""


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """There is no store to read the bytes from."""


class LineFileReads:
    """Open a file of a line in one of the viewer's own direct rooms."""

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

    async def _owners(self, viewer: str) -> frozenset[str]:
        """Every id of the viewer's while they are allowed `direct`."""
        unit = self._primary_unit()
        if unit is None or not await holds_direct(self._access, unit, viewer):
            raise _NotVisible
        return frozenset({viewer, *await self._access.former_persons(viewer)})

    async def _recorded(
        self, viewer: str, key: tuple[int, int, str],
    ) -> tuple[str, str | None]:
        """The recorded type and name of the file `key` names, while its line is shown."""
        row_id, position, sha256 = key
        hits = await self._rows.direct_lines(
            await self._owners(viewer), frozenset({row_id}), portal=None,
            as_of_ms=int(self._clock().timestamp() * 1000))
        for hit in hits:
            if hit.row.id == row_id and shown_text(hit, self._screen) is not None:
                files = shown_files(hit, self._screen)
                if position <= len(files) and files[position - 1].sha256 == sha256:
                    return files[position - 1].media_type, files[position - 1].name
        raise _NotVisible

    async def _open(self, viewer: str, token: str) -> LineFile:
        key = decode_file_key(token)
        if key is None:
            raise _NotVisible
        await self._recorded(viewer, key)
        if self._blobs is None:
            raise _Unsettled
        blob = await self._blobs.open(key=key[2])
        if blob is None:
            raise _NotVisible  # the store answered: its bytes were let go
        # Asked again: checking a large file takes time in which access or the line may go.
        recorded, name = await self._recorded(viewer, key)
        media_type = _served(blob.head, recorded)
        return LineFile(media_type, blob, _saved_as(name), is_inline(media_type))

    async def open(self, viewer: str, token: str) -> Read[LineFile]:
        """The file `token` names; nothing found for a line of anybody else's."""
        observed_at = self._clock()
        try:
            file = await self._open(viewer, token)
        except _NotVisible:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log the viewer or the key
            log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,),
                        complete=False)
        return Read(outcome=ReadOutcome.OK, payload=file, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE)
