"""Declared blob read routes (`GET /v1/{contract}/blobs/{key}`) for Nora's v1 API door."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aiohttp import web

from nora.domain.api import (
    READ_OUTCOMES,
    Caller,
    CallerKind,
    ContractName,
    Read,
    ReadOutcome,
)

from .envelope import ReadEnvelope, ReadSourcePayload, ScopePayload, unavailable_envelope

log = logging.getLogger("nora.web.v1.blobs")

_STABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")
_REF_TEMPLATE = "#/components/schemas/{model}"
_NO_STORE = {"Cache-Control": "no-store"}
_BLOB_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Content-Disposition": "inline",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, no-store",
}
_UNIDENTIFIED: dict[str, Any] = {
    "type": "object",
    "properties": {"error": {"type": "string"}},
    "required": ["error"],
}
_UNAUTHORIZED: dict[str, Any] = {
    "description": "No known caller.",
    "content": {"application/json": {"schema": _UNIDENTIFIED}},
}

RecordRead = Callable[[str, str, str], None]
TraceId = Callable[[], str | None]


@dataclass(frozen=True)
class BlobPayload:
    """Verified blob bytes, sniffed media type and content hash."""

    media_type: str
    data: bytes
    sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.media_type, str) or not self.media_type.strip():
            raise ValueError("BlobPayload.media_type must be non-empty")
        if not isinstance(self.data, bytes):
            raise TypeError("BlobPayload.data must be bytes")
        if not isinstance(self.sha256, str) or not self.sha256.strip():
            raise ValueError("BlobPayload.sha256 must be non-empty")


BlobHandler = Callable[[Caller, str], Awaitable[Read[BlobPayload]]]


@dataclass(frozen=True)
class BlobRoute:
    """One declared blob read route (`GET /v1/{contract}/blobs/{key}`)."""

    contract: ContractName
    stable_name: str
    callers: frozenset[CallerKind]
    media_types: tuple[str, ...]
    handler: BlobHandler

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ContractName):
            raise ValueError(f"unknown contract: {self.contract!r}")
        if not _STABLE_NAME_RE.fullmatch(self.stable_name):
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


def blob_callers(path: str, blobs: Sequence[BlobRoute]) -> frozenset[CallerKind] | None:
    """Return the allowed caller kinds for a concrete blob request path, or None if unmatched."""
    for blob in blobs:
        prefix = f"/v1/{blob.contract.value}/blobs/"
        if path.startswith(prefix):
            rest = path[len(prefix) :]
            if rest and "/" not in rest:
                return blob.callers
    return None


def _etag_matches(values: Sequence[str], etag: str) -> bool:
    weak = f"W/{etag}"
    for raw in values:
        for part in raw.split(","):
            if part.strip() in (etag, weak, "*"):
                return True
    return False


def _serialize_non_ok(read: Read[Any], *, trace_id: str | None) -> dict[str, Any]:
    envelope = ReadEnvelope[Any].model_validate(
        {
            "outcome": read.outcome,
            "payload": None,
            "when": read.observed_at,
            "from": ReadSourcePayload(
                source=read.source,
                complete=read.complete,
                failed=list(read.failed_sources),
            ),
            "scope": ScopePayload(kind=read.scope.kind),
            "trace": trace_id,
        },
    )
    return envelope.model_dump(mode="json", by_alias=True)


def _register_blob_envelope_schema(schemas: dict[str, Any], name: str) -> dict[str, str]:
    raw = ReadEnvelope[None].model_json_schema(by_alias=True, ref_template=_REF_TEMPLATE)
    defs = raw.pop("$defs", None)
    if isinstance(defs, dict):
        for def_name, def_schema in defs.items():
            if schemas.setdefault(def_name, def_schema) != def_schema:
                raise ValueError(f"two different contract types are named {def_name!r}")
    schemas[name] = raw
    return {"$ref": f"#/components/schemas/{name}"}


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

        env_ref = _register_blob_envelope_schema(schemas, f"{blob.stable_name}.envelope")
        etag_hdr = {"description": "Quoted content hash.", "schema": {"type": "string"}}
        cache_hdr = {"description": "private, no-store", "schema": {"type": "string"}}
        paths[blob.path] = {
            "get": {
                "operationId": f"get_{blob.stable_name}",
                "x-nora-contract": blob.contract.value,
                "x-nora-collection": "blobs",
                "x-nora-name": blob.stable_name,
                "x-nora-callers": sorted(caller.value for caller in blob.callers),
                "x-nora-kind": "blob",
                "x-nora-outcomes": list(READ_OUTCOMES),
                "parameters": [
                    {"name": "key", "in": "path", "required": True, "schema": {"type": "string"}},
                    {
                        "name": "If-None-Match",
                        "in": "header",
                        "required": False,
                        "schema": {"type": "string"},
                    },
                ],
                "responses": {
                    "200": {
                        "description": "Blob bytes (outcome is ok).",
                        "headers": {"ETag": etag_hdr, "Cache-Control": cache_hdr},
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
                        "content": {"application/json": {"schema": _UNIDENTIFIED}},
                    },
                    "401": _UNAUTHORIZED,
                    "404": {
                        "description": "Nothing found (outcome is nothing_found).",
                        "content": {"application/json": {"schema": env_ref}},
                    },
                    "503": {
                        "description": "Unavailable: the read, or the check of who is calling.",
                        "content": {
                            "application/json": {"schema": {"anyOf": [env_ref, _UNIDENTIFIED]}},
                        },
                    },
                },
            },
        }


def _make_blob_view(
    route: BlobRoute,
    *,
    caller_key: str,
    record: RecordRead,
    trace_id: TraceId,
) -> Callable[[web.Request], Awaitable[web.Response]]:
    """Build the aiohttp GET handler for one declared blob route."""

    async def _handle(request: web.Request) -> web.Response:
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
                etag = f'"{payload.sha256}"'
                headers = {**_BLOB_HEADERS, "ETag": etag}
                record(route.contract.value, "blobs", ReadOutcome.OK.value)
                if _etag_matches(request.headers.getall("If-None-Match", []), etag):
                    return web.Response(status=304, headers=headers)
                return web.Response(
                    body=payload.data,
                    content_type=payload.media_type,
                    headers=headers,
                )
            body = _serialize_non_ok(read, trace_id=trace_id())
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
) -> None:
    """Register GET handlers for all declared blob routes on `app`."""
    for blob in tuple(blobs):
        app.router.add_get(
            blob.path,
            _make_blob_view(blob, caller_key=caller_key, record=record, trace_id=trace_id),
        )
