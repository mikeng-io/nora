"""Declared blob read routes (`GET /v1/{contract}/blobs/{key}`) for Nora's v1 API door. A file
leaves a piece at a time: the next is read when the client took the last, so a slow client holds a
piece and no connection to the store. One that cannot be finished is cut off, never ended.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import re
import socket
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from aiohttp import web
from pydantic import BaseModel, Field

from nora.domain.api import (
    READ_OUTCOMES,
    Caller,
    CallerKind,
    ContractName,
    Read,
    ReadOutcome,
)
from nora.domain.asker import asker_is_there
from nora.domain.blobs import BROKEN_OFF, CheckedBlob

from .envelope import (
    UNAUTHORIZED_RESPONSE,
    UNIDENTIFIED_SCHEMA,
    ReadEnvelope,
    register_envelope_schema,
    serialize_read_envelope,
    unavailable_envelope,
)
from .outside import OPENED, Mask, leaves_nothing_behind
from .routes import STABLE_NAME_RE, RecordRead, TraceId
from .uploads import BlobUpload, make_upload_view, upload_path_entry

log = logging.getLogger("nora.web.v1.blobs")

#: How long a client may take nothing of what waits for it before it is let go, in seconds.
STALLED_SECONDS = 60.0

_NO_STORE = {"Cache-Control": "no-store"}
_BLOB_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, no-store",
}


#: A download name that cannot break out of the header it is quoted in.
_SAFE_FILENAME = re.compile(r"[A-Za-z0-9._-]{1,160}")
_ENDING = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}\Z")
#: What stands for the comma or the space between two numbers in a file's name.
_AS_SPACES = str.maketrans("_-", "  ")


class BlobRef(BaseModel):
    """The bytes of a file: the key they are read or sent under, their SHA-256 in hex, their type
    and size, and how large a picture is as it is seen."""

    key: str
    hash: str
    media_type: str
    size: int
    width: int | None = Field(
        default=None, description="In pixels; null when it is no picture, or unknown.")
    height: int | None = Field(
        default=None, description="In pixels; null when it is no picture, or unknown.")


@dataclass(frozen=True)
class BlobPayload:
    """A checked file and its sniffed media type. `attachment` is for a type a browser must
    download and never render; it needs the `filename` it is saved under. `name` is the file's own
    name in any script, which a browser prefers to `filename`."""

    media_type: str
    content: CheckedBlob
    filename: str | None = None
    attachment: bool = False
    name: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.media_type, str) or not self.media_type.strip():
            raise ValueError("BlobPayload.media_type must be non-empty")
        if self.filename is not None and not _SAFE_FILENAME.fullmatch(self.filename):
            raise ValueError("BlobPayload.filename must be plain ASCII without quotes or paths")
        if self.attachment and self.filename is None:
            raise ValueError("BlobPayload.attachment needs a filename")
        if self.name is not None and self.filename is None:
            raise ValueError("BlobPayload.name needs a filename beside it")

    def masked(self, mask: Mask) -> BlobPayload:
        """The same, both its names without a coordinate, also one written with `_` or `-` between
        its numbers; the plain name then says only what sort of file it is."""
        def told(said: str) -> str:
            as_read = (kept := mask(said)).translate(_AS_SPACES)
            return kept if (masked := mask(as_read)) == as_read else masked

        if self.filename is None:
            return self
        name = None if self.name is None else told(self.name)
        if name == self.name and told(self.filename) == self.filename:
            return self
        ending = _ENDING.search(self.filename)
        return replace(self, filename="file" + (ending[0] if ending else ""), name=name)

    @property
    def disposition(self) -> str:
        """The `Content-Disposition` these bytes are served with."""
        kind = "attachment" if self.attachment else "inline"
        if self.filename is None:
            return kind
        plain = f'{kind}; filename="{self.filename}"'
        if self.name is None or self.name == self.filename:
            return plain
        return f"{plain}; filename*=UTF-8''{quote(self.name, safe='', errors='replace')}"


BlobHandler = Callable[[Caller, str], Awaitable[Read[BlobPayload]]]


@dataclass(frozen=True)
class BlobRoute:
    """One declared blob route: `GET /v1/{contract}/blobs/{key}`, and the `PUT` of an `upload`."""

    contract: ContractName
    stable_name: str
    callers: frozenset[CallerKind]
    media_types: tuple[str, ...]
    handler: BlobHandler
    upload: BlobUpload | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ContractName):
            raise ValueError(f"unknown contract: {self.contract!r}")
        if not STABLE_NAME_RE.fullmatch(self.stable_name):
            raise ValueError(f"invalid stable name: {self.stable_name!r}")
        if not isinstance(self.callers, frozenset) or any(
            not isinstance(caller, CallerKind) for caller in self.callers
        ):
            raise TypeError("BlobRoute.callers must be a frozenset of CallerKind")
        if (
            not isinstance(self.media_types, tuple)
            or not self.media_types
            or any(not isinstance(mt, str) or not mt.strip() for mt in self.media_types)
        ):
            raise ValueError("BlobRoute.media_types must be a non-empty tuple of media types")
        if not callable(self.handler):
            raise TypeError("BlobRoute.handler must be callable")

    @property
    def path(self) -> str:
        """Canonical blob read path template."""
        return f"/v1/{self.contract.value}/blobs/{{key}}"


def is_blob_path(path: str, blobs: Sequence[BlobRoute]) -> bool:
    """Return True when `path` matches a declared blob route's single-segment path shape."""
    for blob in blobs:
        prefix = f"/v1/{blob.contract.value}/blobs/"
        if path.startswith(prefix):
            rest = path[len(prefix) :]
            if rest and "/" not in rest:
                return True
    return False


def _etag_matches(values: Sequence[str], etag: str) -> bool:
    weak = f"W/{etag}"
    for raw in values:
        for part in raw.split(","):
            if part.strip() in (etag, weak, "*"):
                return True
    return False


def _part(request: web.Request, etag: str, size: int) -> tuple[int, int] | None:
    """The one part asked for as `[start, stop)`; None is the whole, as for an unreadable range."""
    if "Range" not in request.headers or request.headers.get("If-Range", etag) != etag:
        return None
    try:
        asked = request.http_range
    except ValueError:
        return None
    if asked.start < 0:
        return max(0, size + asked.start), size
    return asked.start, size if asked.stop is None else min(asked.stop, size)


def _responses(blob: BlobRoute, env_ref: dict[str, Any]) -> dict[str, Any]:
    """Every answer of a blob route, as its OpenAPI entry says it."""
    etag_hdr = {"description": "Quoted content hash.", "schema": {"type": "string"}}
    cache_hdr = {"description": "private, no-store", "schema": {"type": "string"}}
    name_hdr = {
        "description": "Whether to show or to save it, and the name it is saved under (RFC 6266).",
        "schema": {"type": "string"},
    }
    ranges_hdr = {"description": "bytes", "schema": {"type": "string"}}
    return {
        "200": {
            "description": "Blob bytes (outcome is ok).",
            "headers": {
                "ETag": etag_hdr,
                "Cache-Control": cache_hdr,
                "Accept-Ranges": ranges_hdr,
                "Content-Disposition": name_hdr,
            },
            "content": {
                mt: {"schema": {"type": "string", "format": "binary"}}
                for mt in blob.media_types
            },
        },
        "206": {
            "description": "The part asked for, after the same access check.",
            "headers": {
                "ETag": etag_hdr,
                "Cache-Control": cache_hdr,
                "Accept-Ranges": ranges_hdr,
                "Content-Disposition": name_hdr,
                "Content-Range": {
                    "description": "`bytes first-last/size`.",
                    "schema": {"type": "string"},
                },
            },
            "content": {
                mt: {"schema": {"type": "string", "format": "binary"}}
                for mt in blob.media_types
            },
        },
        "304": {
            "description": "Not modified (matching ETag after access check).",
            "headers": {"ETag": etag_hdr, "Cache-Control": cache_hdr},
        },
        "400": {
            "description": "Unexpected query parameters.",
            "content": {"application/json": {"schema": UNIDENTIFIED_SCHEMA}},
        },
        "401": UNAUTHORIZED_RESPONSE,
        "404": {
            "description": "Nothing found (outcome is nothing_found).",
            "content": {"application/json": {"schema": env_ref}},
        },
        "416": {
            "description": "The part begins past the end of the bytes.",
            "headers": {
                "Content-Range": {
                    "description": "`bytes */size`.",
                    "schema": {"type": "string"},
                },
            },
        },
        "503": {
            "description": "Unavailable: the read, or the check of who is calling.",
            "content": {
                "application/json": {
                    "schema": {"anyOf": [env_ref, UNIDENTIFIED_SCHEMA]},
                },
            },
        },
    }


def add_blob_paths(
    paths: dict[str, Any],
    schemas: dict[str, Any],
    blobs: Sequence[BlobRoute],
) -> None:
    """Validate blob routes for uniqueness and add their OpenAPI entries to `paths`."""
    seen_names: set[str] = {
        op["x-nora-name"]
        for methods in paths.values()
        if isinstance(methods, dict)
        for op in methods.values()
        if isinstance(op, dict) and isinstance(op.get("x-nora-name"), str)
    }
    seen_paths = set(paths)
    for blob in blobs:
        if not isinstance(blob, BlobRoute):
            raise TypeError("blobs entries must be BlobRoute instances")
        if blob.stable_name in seen_names:
            raise ValueError(f"duplicate route stable name: {blob.stable_name!r}")
        prefix = f"/v1/{blob.contract.value}/blobs/{{"
        if blob.path in seen_paths or any(
            existing.startswith(prefix) and "/" not in existing[len(prefix) :]
            for existing in seen_paths
        ):
            raise ValueError(f"duplicate route path: {blob.path!r}")
        seen_names.add(blob.stable_name)
        seen_paths.add(blob.path)

        env_model: Any = ReadEnvelope[None]
        env_ref = register_envelope_schema(schemas, f"{blob.stable_name}.envelope", env_model)
        paths[blob.path] = {
            "get": {
                "operationId": f"get_{blob.stable_name}",
                "summary": "Read the bytes of one file by its key, whole or in part.",
                "x-nora-contract": blob.contract.value,
                "x-nora-collection": "blobs",
                "x-nora-name": blob.stable_name,
                "x-nora-callers": sorted(caller.value for caller in blob.callers),
                "x-nora-kind": "blob",
                "x-nora-outcomes": list(READ_OUTCOMES),
                **({OPENED: True} if CallerKind.MCP in blob.callers else {}),
                "parameters": [
                    {"name": "key", "in": "path", "required": True, "schema": {"type": "string"}},
                    {
                        "name": "If-None-Match",
                        "in": "header",
                        "required": False,
                        "schema": {"type": "string"},
                    },
                    {
                        "name": "Range",
                        "in": "header",
                        "required": False,
                        "description": "One part: `bytes=first-last`, `first-` or `-count`.",
                        "schema": {"type": "string"},
                    },
                    {
                        "name": "If-Range",
                        "in": "header",
                        "required": False,
                        "description": "The ETag the part belongs to; any other gets the whole.",
                        "schema": {"type": "string"},
                    },
                ],
                "responses": _responses(blob, env_ref),
            },
        }
        if blob.upload is not None:
            if blob.upload.stable_name in seen_names:
                raise ValueError(f"duplicate route stable name: {blob.upload.stable_name!r}")
            seen_names.add(blob.upload.stable_name)
            paths[blob.path]["put"] = upload_path_entry(blob.upload, blob.contract, schemas)


def _let_go_when_stalled(request: web.Request) -> None:
    """Have the kernel end the connection once the client takes nothing for `STALLED_SECONDS`."""
    # Only the kernel sees a slow client move: its buffer is refilled in steps of megabytes. It
    # sees room made in steps too, so a client under a few KB/s can count as taking nothing.
    sock = None if request.transport is None else request.transport.get_extra_info("socket")
    if sys.platform == "linux" and sock is not None:
        sock.setsockopt(
            socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, int(STALLED_SECONDS * 1000))


def is_there(request: web.Request) -> bool:
    return request.transport is not None and not request.transport.is_closing()


def _cut_off(request: web.Request) -> None:
    """End the connection at once: the client got less than the length it was told."""
    if request.transport is not None:
        request.transport.abort()


async def _send(
    request: web.Request, response: web.StreamResponse, pieces: AsyncGenerator[bytes, None],
    record: Callable[[str], None],
) -> web.StreamResponse:
    """Send each piece, reading one only when the last was taken; raises only before the status."""
    async with contextlib.aclosing(pieces):
        piece = await anext(pieces, b"")
        # A client that leaves was answered; what the door could not finish is broken off.
        ended = BROKEN_OFF
        try:
            _let_go_when_stalled(request)
            await response.prepare(request)
            while piece:
                await response.write(piece)
                piece = await anext(pieces, b"")
            await response.write_eof()
            ended = ReadOutcome.OK.value
        except ConnectionError:  # the client left, or was let go
            ended = ReadOutcome.OK.value
            _cut_off(request)
        except Exception as exc:  # noqa: BLE001 — too late for a status; never log the key
            log.error("api blob broken off: error=%s", type(exc).__name__)
            _cut_off(request)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is None or not task.cancelling():  # its next piece was not read: it left
                ended = ReadOutcome.OK.value
            raise
        finally:
            record(ended)
    return response


class _Sending:
    """The blob requests being answered now, so that stopping the door ends them."""

    def __init__(self) -> None:
        self._now: dict[asyncio.Task[Any], web.Request] = {}

    async def run(
        self, request: web.Request, handle: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("a request is answered in a task")
        self._now[task] = request
        # Its own task, so this ends with the request.
        asker_is_there.set(functools.partial(is_there, request))
        try:
            return await handle(request)
        finally:
            del self._now[task]

    async def end(self, _app: web.Application) -> None:
        """Cut every answer off; what a client did not take yet is freed with its connection."""
        for task, request in tuple(self._now.items()):
            _cut_off(request)
            task.cancel()


def _make_blob_view(
    route: BlobRoute,
    *,
    caller_key: str,
    record: RecordRead,
    trace_id: TraceId,
    mask: Mask,
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    """Build the aiohttp GET handler for one declared blob route."""

    async def _handle(request: web.Request) -> web.StreamResponse:
        caller: Caller = request[caller_key]
        if caller.kind not in route.callers:
            return web.json_response({"error": "not_found"}, status=404)
        if request.query:
            return web.json_response({"error": "bad_request"}, status=400)
        key = request.match_info["key"]
        try:
            read = await route.handler(caller, key)
            if read.outcome is ReadOutcome.OK:
                payload = read.payload
                if (
                    not isinstance(payload, BlobPayload)
                    or payload.media_type not in route.media_types
                ):
                    raise TypeError("blob handler returned an undeclared payload or media type")
                if caller.outside and not await leaves_nothing_behind(
                        payload.media_type, payload.content, mask):
                    read = replace(read, outcome=ReadOutcome.NOTHING_FOUND, payload=None)
            if read.outcome is ReadOutcome.OK and isinstance(payload := read.payload, BlobPayload):
                payload = payload.masked(mask) if caller.outside else payload
                content = payload.content
                ended = functools.partial(record, route.contract.value, "blobs")
                etag = f'"{content.sha256}"'
                headers = {
                    **_BLOB_HEADERS,
                    "Content-Disposition": payload.disposition,
                    "ETag": etag,
                    "Accept-Ranges": "bytes",
                }
                if _etag_matches(request.headers.getall("If-None-Match", []), etag):
                    ended(ReadOutcome.OK.value)
                    return web.Response(status=304, headers=headers)
                size = content.size
                part = _part(request, etag, size)
                start, stop = part or (0, size)
                if part is not None and start >= size:
                    ended(ReadOutcome.OK.value)
                    headers["Content-Range"] = f"bytes */{size}"
                    return web.Response(status=416, headers=headers)
                if part is not None:
                    headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
                response = web.StreamResponse(status=200 if part is None else 206, headers=headers)
                response.content_type = payload.media_type
                response.content_length = stop - start
                return await _send(request, response, content.pieces(start, stop), ended)
            body = serialize_read_envelope(read, payload=None, trace_id=trace_id())
            status = 404 if read.outcome is ReadOutcome.NOTHING_FOUND else 503
            record(route.contract.value, "blobs", read.outcome.value)
            return web.json_response(body, status=status, headers=_NO_STORE)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable, never log the key
            log.error(
                "api blob read failed: contract=%s error=%s",
                route.contract.value,
                type(exc).__name__,
            )
            record(route.contract.value, "blobs", ReadOutcome.UNAVAILABLE.value)
            return web.json_response(
                unavailable_envelope(
                    source=route.stable_name,
                    when=datetime.now(UTC),
                    trace_id=trace_id(),
                ),
                status=503,
                headers=_NO_STORE,
            )

    return _handle


def register_blob_routes(
    app: web.Application,
    blobs: Sequence[BlobRoute],
    caller_key: str,
    record: RecordRead,
    trace_id: TraceId,
    *,
    mask: Mask,
    portal_origin: str | None = None,
) -> None:
    """Register the handlers of all declared blob routes; stopping `app` ends what they do."""
    sending = _Sending()
    app.on_shutdown.append(sending.end)
    for blob in tuple(blobs):
        view = _make_blob_view(
            blob, caller_key=caller_key, record=record, trace_id=trace_id, mask=mask)
        app.router.add_get(blob.path, functools.partial(sending.run, handle=view),
                           allow_head=False)
        if blob.upload is not None:
            take = make_upload_view(
                blob.upload, blob.contract, caller_key=caller_key, portal_origin=portal_origin,
                record=record, trace_id=trace_id)
            app.router.add_put(blob.path, functools.partial(sending.run, handle=take))
