"""A person's message to Nora on her own surface: the line it is recorded as, and the ports
that find it by its operation and write it with the turn it is owed."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from nora.domain.asked_about import AboutReference
from nora.domain.media import MediaBlob, SentFile, blobs_from_media_json, media_json
from nora.domain.models import NormalizedMessage

#: The most characters one message holds once trimmed.
MESSAGE_MAX_CHARS = 4000
#: The most files one message carries, as many as Discord and Instagram take in one.
ATTACHMENTS_MAX = 10
#: The most characters of a file's name.
FILE_NAME_MAX_CHARS = 255

#: A line's id as `GET /v1/graph/messages` gives it: a positive number, no other spelling.
_ROW_ID = re.compile(r"[1-9][0-9]{0,9}")
#: The largest id `messages.id` can hold: a larger one names no line, and the database refuses it.
_ROW_ID_MAX = 2**31 - 1


def row_id_of(message_id: str) -> int | None:
    """The row id a client's `message_id` names, or None when it names none."""
    if not _ROW_ID.fullmatch(message_id) or int(message_id) > _ROW_ID_MAX:
        return None
    return int(message_id)


@dataclass(frozen=True, slots=True)
class AttachedFile:
    """A file a message carries: the key its sender uploaded it under, the name they gave it, and
    whether they spoke it into the portal as a voice note."""

    key: UUID
    name: str | None = None
    voice: bool = False


@dataclass(frozen=True, slots=True)
class FilesTaken:
    """The uploads a line takes with it: `keys` of whoever holds one of the ids `owners`."""

    owners: frozenset[str]
    keys: frozenset[UUID]


class UnknownFileError(Exception):
    """A key names no file its sender has uploaded and not yet sent."""


class SentFiles(Protocol):
    """The files people uploaded and did not send yet (`nora.media`)."""

    async def find(self, owners: frozenset[str], keys: frozenset[UUID]) -> Mapping[UUID, SentFile]:
        """The files among `keys` that one of `owners` uploaded and that may still be sent."""
        ...


@dataclass(frozen=True, slots=True)
class LineReference:
    """The line a person's message answers, by row id, and the part of it they picked and that
    line says; never words the person claims she said."""

    row_id: int
    part: str | None


def line_envelope(
    digest: str, reference: LineReference | None, about: AboutReference | None = None,
    client_sign_in: str | None = None,
) -> dict[str, Any]:
    """What a person's portal line keeps in `raw_json`: the digest of what was asked, its
    references as they were kept, and which client sign-in sent it, where no browser did."""
    kept: dict[str, Any] = {"digest": digest}
    if client_sign_in is not None:
        kept["client_sign_in"] = client_sign_in
    if reference is not None:
        kept["reply_to"] = {"row_id": reference.row_id, "part": reference.part}
    if about is not None:
        kept["about"] = {"kind": about.kind, "id": about.id}
    return kept


def read_envelope(raw_json: str | None) -> tuple[str | None, LineReference | None]:
    """The digest and reference a person's portal line keeps; (None, None) on a line before them."""
    raw = json.loads(raw_json) if raw_json else {}
    held = raw.get("reply_to") if isinstance(raw, dict) else None
    digest = raw.get("digest") if isinstance(raw, dict) else None
    reference = (LineReference(int(held["row_id"]), held.get("part"))
                 if isinstance(held, dict) else None)
    return (digest if isinstance(digest, str) else None), reference


def answered_turn(raw_json: str | None) -> int | None:
    """The turn a line of hers in a portal room answers, by its handle `turn:<id>:<n>`; None for
    a heads-up or a line no turn wrote. One recorded before lines said whether they answer
    answers, as its turn counts it."""
    raw = json.loads(raw_json) if raw_json else {}
    if not isinstance(raw, dict) or raw.get("fulfils") is False:
        return None
    parts = str(raw.get("message_id", "")).split(":")
    return int(parts[1]) if len(parts) == 3 and parts[0] == "turn" and parts[1].isdigit() else None


def files_envelope(said: str, kept: tuple[MediaBlob, ...]) -> dict[str, Any]:
    """What a person's line with files keeps in `raw_json` for them alone: their words without
    the marks of the files, and the files as they sent them, in order."""
    return {"said": said, "files": json.loads(media_json(kept) or "[]")}


def files_kept(raw_json: str | None) -> tuple[MediaBlob, ...] | None:
    """The files of a person's portal line as they sent them; None on every other line."""
    raw = json.loads(raw_json) if raw_json else {}
    held = raw.get("files") if isinstance(raw, dict) else None
    return None if held is None else blobs_from_media_json(json.dumps(held))


def said_with_files(raw_json: str | None) -> str | None:
    """The words of a portal line that carried files, where its record also names what was sent;
    None on every other line."""
    raw = json.loads(raw_json) if raw_json else {}
    said = raw.get("said") if isinstance(raw, dict) else None
    return said if isinstance(said, str) else None


@dataclass(frozen=True, slots=True)
class PortalLine:
    """A line said in a portal room, found by the operation that recorded it."""

    message_id: int
    #: What it said, or None when it can no longer be read.
    body: str | None
    recorded_at: datetime
    #: The digest of what its operation asked; None on a line recorded before there was one.
    digest: str | None = None


@dataclass(frozen=True, slots=True)
class PortalMessageRecord:
    """What a `message` operation recorded: never its text."""

    id: UUID
    message_id: str
    recorded_at: datetime


class PortalLines(Protocol):
    """The portal room's lines by operation, and the one write of a line with its turn."""

    async def find(self, owners: frozenset[str], operation_id: UUID) -> PortalLine | None:
        """The line one of `owners` recorded for `operation_id` in their portal room, or None."""
        ...

    async def record(
        self, message: NormalizedMessage, *, person_id: str, files: FilesTaken | None = None,
    ) -> int:
        """Commit the line, owned by `person_id`, with its owed turn, taking `files` from what is
        still to be sent; its row id. `UnknownFileError` when one of them no longer is."""
        ...
