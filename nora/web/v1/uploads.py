"""How a declared blob route takes a file in (`PUT /v1/{contract}/blobs/{key}`): under a key the
client made and the digest it says the bytes have. The bytes go on a piece at a time."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from aiohttp import web
from pydantic import BaseModel

from nora.domain.api import READ_OUTCOMES, Caller, CallerKind, ContractName, Read, ReadOutcome
from nora.domain.blobs import PIECE_BYTES, BlobBrokenError, BlobKeyTakenError

from .body import PERSON_PARAMETER, refused_sender
from .envelope import (
    UNAUTHORIZED_RESPONSE,
    UNIDENTIFIED_SCHEMA,
    ReadEnvelope,
    register_envelope_schema,
    serialize_item_read,
    unavailable_envelope,
)
from .routes import STABLE_NAME_RE, RecordRead, TraceId

log = logging.getLogger("nora.web.v1.uploads")

#: How long a client may send nothing of a file it began before it is let go, in seconds.
STALLED_SECONDS = 60.0

#: RFC 9530: the digest of the bytes, in base64 between colons.
_DIGEST = re.compile(r"sha-256=:([A-Za-z0-9+/]{43}=):")
_DIGEST_PARAMETER: dict[str, Any] = {
    "name": "Content-Digest",
    "in": "header",
    "required": True,
    "description": "The SHA-256 of the whole file, worked out by the client before it sends: "
    "`sha-256=:base64:` (RFC 9530).",
    "schema": {"type": "string", "pattern": f"^{_DIGEST.pattern}$"},
}

#: `(caller, key, sha256, pieces)`: takes the file in. `BlobBrokenError` when the bytes are not
#: the ones promised, `BlobKeyTakenError` when the caller's key already names another file.
UploadHandler = Callable[[Caller, UUID, str, AsyncIterator[bytes]], Awaitable[Read[Any]]]


class _TooLargeError(Exception):
    """More bytes came than the route takes."""


@dataclass(frozen=True)
class BlobUpload:
    """What a blob route takes in, from whom, and what it answers about it."""

    stable_name: str
    callers: frozenset[CallerKind]
    item_type: type[BaseModel]
    max_bytes: int
    handler: UploadHandler

    def __post_init__(self) -> None:
        if not STABLE_NAME_RE.fullmatch(self.stable_name):
            raise ValueError(f"invalid stable name: {self.stable_name!r}")
        if not isinstance(self.callers, frozenset) or any(
            not isinstance(caller, CallerKind) for caller in self.callers
        ):
            raise TypeError("BlobUpload.callers must be a frozenset of CallerKind")
        if not callable(self.handler):
            raise TypeError("BlobUpload.handler must be callable")


def upload_path_entry(
    upload: BlobUpload, contract: ContractName, schemas: dict[str, Any],
) -> dict[str, Any]:
    """The OpenAPI entry of the `PUT`."""
    env_model: Any = ReadEnvelope[upload.item_type]  # type: ignore[name-defined]
    ref = register_envelope_schema(schemas, f"{upload.stable_name}.envelope", env_model)

    def _said(description: str, *shapes: dict[str, Any]) -> dict[str, Any]:
        schema = shapes[0] if len(shapes) == 1 else {"anyOf": list(shapes)}
        return {"description": description, "content": {"application/json": {"schema": schema}}}

    return {
        "operationId": f"put_{upload.stable_name}",
        "summary": "Send in the bytes of one file, under a key the client made.",
        "x-nora-contract": contract.value,
        "x-nora-collection": "blobs",
        "x-nora-name": upload.stable_name,
        "x-nora-callers": sorted(caller.value for caller in upload.callers),
        "x-nora-kind": "upload",
        "x-nora-outcomes": list(READ_OUTCOMES),
        "description": "An upload that is cut off gets no answer and holds nothing; there is no "
        "going on from the middle. Send the whole file again under the same key. That is also "
        "what to do when an answer was lost: a file already held answers 200 at once, with what "
        "it said the first time.",
        "parameters": [
            {
                "name": "key", "in": "path", "required": True,
                "description": "Made by the client: a new UUID for each file picked. It is what "
                "a message names the file by, and it means nothing to anybody else.",
                "schema": {"type": "string", "format": "uuid"},
            },
            _DIGEST_PARAMETER,
            PERSON_PARAMETER,
        ],
        "requestBody": {
            "required": True,
            "description": "The bytes. Their type is told from them, never from a header.",
            "content": {"application/octet-stream": {
                "schema": {"type": "string", "format": "binary"}}},
        },
        "responses": {
            "200": _said("The file is held under the key.", ref),
            "400": _said("Malformed request, or `digest_mismatch`: other bytes came than the "
                         "digest names.", UNIDENTIFIED_SCHEMA),
            "401": UNAUTHORIZED_RESPONSE,
            "403": _said("Request origin refused for a browser session, or `different_person` "
                         "when `Nora-Person` names somebody else.", UNIDENTIFIED_SCHEMA),
            "404": _said("The caller may not send a file here (outcome is nothing_found).", ref),
            "409": _said("`key_taken`: the caller's key already names another file.",
                         UNIDENTIFIED_SCHEMA),
            "413": _said("`payload_too_large`: larger than this Nora takes.",
                         UNIDENTIFIED_SCHEMA),
            "503": _said("Unavailable: the store, the check of who is calling, or a file that "
                         "stopped coming. Send it again under the same key.",
                         ref, UNIDENTIFIED_SCHEMA),
        },
    }


def _promised(request: web.Request) -> str | None:
    """The SHA-256 the client says the bytes have, in hex; None when it says none."""
    said = request.headers.getall("Content-Digest", [])
    found = _DIGEST.fullmatch(said[0].strip()) if len(said) == 1 else None
    if found is None:
        return None
    try:
        return base64.b64decode(found[1], validate=True).hex()
    except binascii.Error:
        return None


async def _pieces(request: web.Request, limit: int) -> AsyncIterator[bytes]:
    """The body as it comes. Raises past `limit`, and when the client is cut off or stalls."""
    size = 0
    while True:
        async with asyncio.timeout(STALLED_SECONDS):
            piece = await request.content.read(PIECE_BYTES)
        if not piece:
            return
        size += len(piece)
        if size > limit:
            raise _TooLargeError
        yield piece


def _refused(error: str, status: int) -> web.Response:
    return web.json_response({"error": error}, status=status)


def make_upload_view(
    upload: BlobUpload,
    contract: ContractName,
    *,
    caller_key: str,
    portal_origin: str | None,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    """Build the aiohttp PUT handler for one declared upload."""

    async def _handle(request: web.Request) -> web.StreamResponse:
        caller: Caller = request[caller_key]
        if caller.kind not in upload.callers:
            return _refused("not_found", 404)
        if (refused := refused_sender(request, caller, portal_origin)) is not None:
            return refused
        promised = _promised(request)
        try:
            key = UUID(request.match_info["key"])
        except ValueError:
            return _refused("bad_request", 400)
        if request.query or promised is None:
            return _refused("bad_request", 400)
        if (request.content_length or 0) > upload.max_bytes:
            return _refused("payload_too_large", 413)
        try:
            read = await upload.handler(
                caller, key, promised, _pieces(request, upload.max_bytes))
            status, body = serialize_item_read(
                read, item_type=upload.item_type, trace_id=trace_id())
            outcome = read.outcome
        except _TooLargeError:
            return _refused("payload_too_large", 413)
        except BlobBrokenError:
            return _refused("digest_mismatch", 400)
        except BlobKeyTakenError:
            return _refused("key_taken", 409)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable, never log the key
            log.error("api upload failed: contract=%s error=%s",
                      contract.value, type(exc).__name__)
            outcome, status = ReadOutcome.UNAVAILABLE, 503
            body = unavailable_envelope(
                source=upload.stable_name, when=datetime.now(UTC), trace_id=trace_id())
        record(contract.value, "uploads", outcome.value)
        return web.json_response(
            body, status=404 if outcome is ReadOutcome.NOTHING_FOUND else status,
            headers={"Cache-Control": "no-store"})

    return _handle
