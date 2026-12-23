"""Read use case for the bytes of a direct line's file (`GET /v1/files/blobs/{key}`): for the
holder of the room the line was said in, and as whole as the line itself is still shown."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from nora.conversation.app.audience import holds_direct
from nora.conversation.app.direct_transcript import TextScreen, shown_files, shown_text
from nora.conversation.domain.direct_transcript import DirectAccess, TranscriptRows
from nora.conversation.domain.line_files import decode_file_key
from nora.domain.api import Read, ReadOutcome, Scope, ScopeKind
from nora.domain.blobs import CheckedBlob, CheckedBlobs
from nora.domain.computer_exports import file_names, is_inline, sniff_export_head

log = logging.getLogger("nora.conversation.line_files")

_SOURCE = "conversation.blobs"
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)


@dataclass(frozen=True)
class LineFile:
    """One checked file, as the type the line lists it as, the names it is saved under, a plain
    one and its own, and whether a browser may show it."""

    media_type: str
    blob: CheckedBlob
    filename: str
    name: str
    inline: bool


def _shows(head: bytes, listed: str) -> bool:
    """Whether a browser may show it in place: only what begins as the type it is listed as."""
    proved = sniff_export_head(head)
    return is_inline(listed) and (proved == listed or (
        proved in ("video/webm", "video/mp4") and listed == proved.replace("video/", "audio/")))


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

    async def _listed(
        self, viewer: str, key: tuple[str, int, str],
    ) -> tuple[str, str | None]:
        """The type and name listed of the file `key` names, while its line is shown."""
        line, position, sha256 = key
        hit = await self._rows.direct_line(
            await self._owners(viewer), line, as_of_ms=int(self._clock().timestamp() * 1000))
        if hit is not None and shown_text(hit, self._screen) is not None:
            files = shown_files(hit, self._screen)
            if position <= len(files) and files[position - 1].sha256 == sha256:
                return files[position - 1].media_type, files[position - 1].name
        raise _NotVisible

    async def keys(self, viewer: str, lines: Collection[int]) -> Mapping[int, tuple[str, ...]]:
        """The key of each file of the direct lines among `lines` that the viewer is shown now, by
        row, in the order they were sent. A line they are not shown is absent. Raises when that
        cannot be told."""
        try:
            owners = await self._owners(viewer)
        except _NotVisible:
            return {}
        hits = await self._rows.direct_lines(
            owners, frozenset(lines), as_of_ms=int(self._clock().timestamp() * 1000), portal=None)
        return {hit.row.id: tuple(file.key for file in shown_files(hit, self._screen))
                for hit in hits if shown_text(hit, self._screen) is not None}

    async def _open(self, viewer: str, token: str) -> LineFile:
        key = decode_file_key(token)
        if key is None:
            raise _NotVisible
        await self._listed(viewer, key)
        if self._blobs is None:
            raise _Unsettled
        blob = await self._blobs.open(key=key[2])
        if blob is None:
            raise _NotVisible  # the store answered: its bytes were let go
        # Asked again: checking a large file takes time in which access or the line may go.
        listed, name = await self._listed(viewer, key)
        return LineFile(listed, blob, *file_names(name or "", name or ""),
                        _shows(blob.head, listed))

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
