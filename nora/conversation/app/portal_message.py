"""Use case for `intake` `message`: a person says something to Nora in their portal room."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from nora.conversation.app.direct_transcript import TextScreen, shown_files, shown_text
from nora.conversation.domain.direct_transcript import DirectAccess, TranscriptRows
from nora.conversation.domain.portal_message import (
    AttachedFile,
    FilesTaken,
    LineReference,
    PortalLine,
    PortalLines,
    PortalMessageRecord,
    SentFiles,
    UnknownFileError,
    files_envelope,
    line_envelope,
    row_id_of,
)
from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    operation_digest,
)
from nora.domain.asked_about import AboutReference
from nora.domain.lineage import PORTAL
from nora.domain.managed import Verdict
from nora.domain.management import Scope as AccessScope
from nora.domain.management import ScopeKind as AccessScopeKind
from nora.domain.media import MediaBlob, MediaRef, SentFile, label_for, render_placeholder
from nora.domain.models import NormalizedMessage, Quote
from nora.domain.prompt import contains_source_span

log = logging.getLogger("nora.conversation.portal_message")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "intake.messages"

Answer = OperationAnswer[PortalMessageRecord]


def _now_utc() -> datetime:
    return datetime.now(UTC)


class _NotHers(Exception):  # noqa: N818 — becomes the one `rejected` answer
    """The reference names no line of hers in the sender's portal room that is shown."""


def _asked(text: str, reply_to: tuple[str, str | None] | None,
           about: AboutReference | None, attachments: tuple[AttachedFile, ...] = ()) -> str:
    """The digest of what a `message` asks: its text, its references and its files as sent."""
    asked: dict[str, object] = {"text": text, "reply_to": None if reply_to is None else {
        "message_id": reply_to[0], "part": reply_to[1]}}
    if about is not None:  # absent, so that a line from before it repeats as the same record
        asked["about"] = {"kind": about.kind, "id": about.id}
    if attachments:  # one without files keeps the digest it had before a message could carry any
        asked["attachments"] = [
            {"key": str(f.key), "name": f.name, "voice": f.voice} for f in attachments]
    return operation_digest(asked)


def _with_files(
    message: NormalizedMessage, attachments: tuple[AttachedFile, ...],
    held: Mapping[UUID, SentFile],
) -> NormalizedMessage:
    """The line with its files, those Nora may not have as a bare mark."""
    kept, refs, reads, marks = [], [], [], []
    for f in attachments:
        sent = replace(held[f.key].kept, filename=f.name)
        read = held[f.key].read or MediaBlob("", sent.media_type, 0)
        ref = MediaRef(platform_id=read.sha256, media_type=read.media_type, size=read.size,
                       voice_note=f.voice and read.media_type.startswith("audio/"))
        kept.append(sent)
        marks.append(render_placeholder(label_for(ref), read.handle))
        if read.sha256:
            refs.append(ref)
            reads.append(replace(read, filename=f.name))
    return replace(message, body=" ".join(filter(None, (message.body, *marks))),
                   raw={**message.raw, **files_envelope(message.body, tuple(kept))},
                   media=tuple(refs), media_blobs=tuple(reads))


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


class PortalMessages:
    """Record a person's message once per operation id, with the turn it is owed, and read it
    back. Nora stamps the room, the sender and the time; the request says only the text."""

    def __init__(
        self,
        *,
        lines: PortalLines,
        access: DirectAccess,
        primary_unit: Callable[[], str | None],
        answered: bool,
        clock: Callable[[], datetime] = _now_utc,
        transcript: TranscriptRows | None = None,
        screen: TextScreen | None = None,
        files: SentFiles | None = None,
    ) -> None:
        self._lines = lines
        self._files = files
        # Her lines by id and what the API shows of them; a reference without both is unavailable.
        self._transcript = transcript
        self._screen = screen
        self._access = access
        self._primary_unit = primary_unit
        # Whether a runner answers portal turns: nothing is accepted that nobody would answer.
        self._answered = answered
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, observed_at: datetime,
                record: PortalMessageRecord | None = None) -> Answer:
        failed = outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=outcome, payload=record, observed_at=observed_at, source=_SOURCE,
            scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed,
        )

    def _repeat(self, line: PortalLine, operation_id: UUID, text: str, asked: str,
                observed_at: datetime, only_text: bool = True) -> Answer:
        """Same digest, same record; a line before digests compares its text and held no more."""
        same = line.digest == asked if line.digest is not None else (
            only_text and line.body == text)
        if not same:
            return self._answer(OperationOutcome.REJECTED, observed_at)
        return self._answer(OperationOutcome.COMPLETE, observed_at, PortalMessageRecord(
            id=operation_id, message_id=str(line.message_id), recorded_at=line.recorded_at))

    async def _owners(self, actor: str) -> frozenset[str]:
        return frozenset({actor, *await self._access.former_persons(actor)})

    async def _admitted(self, actor: str) -> tuple[OperationOutcome | None, str]:
        """`direct` on the primary unit: `None` and the unit when allowed, else the outcome."""
        unit = self._primary_unit()
        if not self._answered or unit is None:
            return OperationOutcome.UNAVAILABLE, ""
        result = await self._access.check(
            scope=AccessScope(AccessScopeKind.UNIT, unit), person_id=actor, permit="direct",
        )
        if result.verdict is Verdict.DENIED:
            return OperationOutcome.DENIED, unit
        if result.verdict is not Verdict.ALLOWED:
            return OperationOutcome.UNAVAILABLE, unit
        return None, unit

    async def _reference(self, owners: frozenset[str], row_id: int, part: str | None,
                         observed_at: datetime) -> Quote:
        """Her shown line `row_id` in the sender's portal room, with `part` only if it says it."""
        if self._transcript is None or self._screen is None:
            raise LookupError("portal line reader unwired")
        hits = await self._transcript.direct_lines(
            owners, frozenset({row_id}), as_of_ms=int(observed_at.timestamp() * 1000))
        hit = next((h for h in hits if h.row.id == row_id and h.row.is_nora), None)
        said = shown_text(hit, self._screen) if hit is not None else None
        # A line of hers may be a picture and no words.
        if hit is None or said is None or not (said or shown_files(hit, self._screen)):
            raise _NotHers
        kept = part if part is not None and contains_source_span(part, said) else None
        return Quote(author_id=hit.row.sender_id, text="", quoted_ts=hit.row.ts,
                     row_id=row_id, part=kept)

    async def _held(
        self, owners: frozenset[str], keys: frozenset[UUID],
    ) -> Mapping[UUID, SentFile]:
        """The sender's own uploads by key; `UnknownFileError` when one is not theirs to send."""
        if self._files is None:
            raise LookupError("uploads unwired")
        held = await self._files.find(owners, keys)
        if not keys <= held.keys():
            raise UnknownFileError
        return held

    async def take(self, *, actor: str, operation_id: UUID, text: str,
                   reply_to: tuple[str, str | None] | None = None,
                   about: AboutReference | None = None,
                   attachments: tuple[AttachedFile, ...] = ()) -> Answer:
        """Record `text` as `actor`'s line in their portal room, with its owed turn. `reply_to` is
        a `message_id` and a picked part, as the request gave them, and `attachments` files the
        actor uploaded, which go with this line alone. `about` is kept as sent, so its answer tells
        nothing of whether it exists: it resolves as the turn runs."""
        observed_at = self._clock()
        asked = _asked(text, reply_to, about, attachments)
        keys = frozenset(f.key for f in attachments)
        only_text = reply_to is None and about is None and not attachments
        row_id = row_id_of(reply_to[0]) if reply_to is not None else None
        try:
            owners = await self._owners(actor)
            if (line := await self._lines.find(owners, operation_id)) is not None:
                return self._repeat(line, operation_id, text, asked, observed_at, only_text)
            refused, unit = await self._admitted(actor)
            if refused is not None:
                return self._answer(refused, observed_at)
            if reply_to is not None and row_id is None:
                raise _NotHers
            quote = None if row_id is None or reply_to is None else await self._reference(
                owners, row_id, reply_to[1], observed_at)
            held = await self._held(owners, keys) if keys else {}
        except (_NotHers, UnknownFileError):
            return self._answer(OperationOutcome.REJECTED, observed_at)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log the person or the text
            log.error("portal message refused: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, observed_at)
        message = NormalizedMessage(
            platform=PORTAL, conversation_id=actor, conversation_type="dm", sender_id=actor,
            sender_name=None, timestamp=int(observed_at.timestamp() * 1000), body=text,
            raw=line_envelope(asked, None if quote is None or quote.row_id is None
                              else LineReference(quote.row_id, quote.part), about),
            message_id=str(operation_id), admitted_unit=unit, quote=quote, about=about,
        )
        if attachments:
            message = _with_files(message, attachments, held)
        try:
            recorded = await self._lines.record(
                message, person_id=actor, files=FilesTaken(owners, keys) if keys else None)
        except Exception as exc:  # noqa: BLE001 — a race on the id, or a write that failed
            log.warning("portal message write failed: error=%s", type(exc).__name__)
            return await self._after_failed_write(
                owners, operation_id, text, asked, observed_at, only_text,
                gone=isinstance(exc, UnknownFileError))
        return self._answer(OperationOutcome.COMPLETE, observed_at, PortalMessageRecord(
            id=operation_id, message_id=str(recorded),
            recorded_at=datetime.fromtimestamp(message.timestamp / 1000, tz=UTC)))

    async def _after_failed_write(
        self, owners: frozenset[str], operation_id: UUID, text: str, asked: str,
        observed_at: datetime, only_text: bool, *, gone: bool,
    ) -> Answer:
        """Read again: a line found is the one a concurrent send wrote, or this one committed."""
        # With none, a file `gone` meanwhile went with another message or its time ran out.
        try:
            line = await self._lines.find(owners, operation_id)
        except Exception as exc:  # noqa: BLE001 — whether it committed is unknown
            log.error("portal message read-back failed: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, observed_at)
        if line is None:
            return self._answer(OperationOutcome.REJECTED if gone
                                else OperationOutcome.UNAVAILABLE, observed_at)
        return self._repeat(line, operation_id, text, asked, observed_at, only_text)

    async def get(self, actor: str, *, operation_id: str) -> Read[PortalMessageRecord]:
        """Read back one of `actor`'s own messages, also one a former id of theirs sent; asks
        no access, since an identity once used stays used."""
        observed_at = self._clock()
        parsed = _parse_uuid(operation_id)
        try:
            line = None if parsed is None else await self._lines.find(
                await self._owners(actor), parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("portal message read failed: error=%s", type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False,
            )
        if line is None or parsed is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE)
        return Read(
            outcome=ReadOutcome.OK, observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE,
            payload=PortalMessageRecord(id=parsed, message_id=str(line.message_id),
                                        recorded_at=line.recorded_at),
        )
