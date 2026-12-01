"""URL-keyed HTTP responses and redacted fetch evidence for an isolated case."""

from __future__ import annotations

import base64
import ipaddress
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp.client_proto import ResponseHandler
from aiohttp.http_writer import StreamWriter
from multidict import CIMultiDict, CIMultiDictProxy
from pydantic import BaseModel
from yarl import URL

from nora.subject.eval_evidence import current

WORLD_FETCH = "world.fetch"
WORLD_UNAVAILABLE = "world.unavailable"
WORLD_BROWSER_INTERNAL = "world.browser_internal"
# Public to the production address classifier. The isolation guard refuses it.
SYNTHETIC_ADDRESS = "192.0.0.9"


def http_origin(url: str) -> tuple[str, str]:
    origin = urlsplit(url)
    scheme = {"ws": "http", "wss": "https"}.get(origin.scheme, origin.scheme)
    return scheme, origin.netloc


def http_url(value: str) -> URL:
    url = URL(value)
    if url.scheme not in {"http", "https"} or not url.host:
        raise ValueError("expected an absolute HTTP URL")
    return url.with_fragment(None)


def redacted_url(url: URL) -> str:
    return str(url.with_user(None).with_query([(key, "") for key in url.query]))


def endpoint_field(name: str) -> bool:
    return (name in {"url", "endpoint"} or name.endswith("_url")) and not name.startswith(
        "public_")


def config_endpoints(node: Any) -> Iterator[URL]:
    """Yield configured HTTP endpoints using the same field rule as binding."""
    if isinstance(node, BaseModel):
        for name in type(node).model_fields:
            value = getattr(node, name)
            if isinstance(value, str) and endpoint_field(name):
                if value.startswith(("http://", "https://")):
                    yield http_url(value)
            else:
                yield from config_endpoints(value)
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from config_endpoints(value)
    elif isinstance(node, (tuple, list)):
        for value in node:
            yield from config_endpoints(value)


def is_ip_literal(host: str | bytes) -> bool:
    try:
        ipaddress.ip_address(host.decode("ascii") if isinstance(host, bytes) else host)
    except ValueError:
        return False
    return True


def decode_base64_body(value: Any) -> bytes:
    if isinstance(value, str):
        try:
            return base64.b64decode(value, validate=True)
        except ValueError:
            pass
    raise ValueError("invalid world response base64")


@dataclass(frozen=True, slots=True)
class ReplayResponse:
    status: int
    headers: Mapping[str, str]
    body_bytes: bytes


URL_UNAVAILABLE = ReplayResponse(503, {}, b"external response unavailable")


def _response(row: dict[str, Any], url: URL) -> ReplayResponse:
    if "outage" in row:
        return ReplayResponse(row["outage"], {}, b"")
    response = row["response"]
    headers = CIMultiDict(response.get("headers", {}))
    if "base64" in response:
        headers.setdefault("Content-Type", "application/octet-stream")
        return ReplayResponse(response["status"], headers, decode_base64_body(response["base64"]))
    body = ""
    if "json" in response:
        headers.setdefault("Content-Type", "application/json")
        body = json.dumps(response["json"])
    elif "text" in response:
        headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        body = response["text"]
    elif "chunks" in response:
        headers.setdefault("Content-Type", "text/event-stream")
        body = "".join(f"data: {json.dumps(chunk, separators=(',', ':'))}\n\n"
                       for chunk in response["chunks"]) + "data: [DONE]\n\n"
    return ReplayResponse(response["status"], headers,
                          body.replace("${service_origin}", str(url.origin())).encode())


class UrlWorld:
    """One opening of a case's URL set and its in-memory attempt identities."""

    def __init__(self, rows: Mapping[str, Any] | None) -> None:
        self.owns_urls = rows is not None
        self._rows = {http_url(url): row for url, row in (rows or {}).items()}
        self._attempts: dict[str, URL] = {}
        self._config: tuple[URL, ...] = ()

    def bind_config(self, cfg: BaseModel) -> None:
        self._config = tuple(config_endpoints(cfg))

    def config_owns(self, url: URL) -> bool:
        return any(url.origin() == endpoint.origin() and (
            url.path == endpoint.path or url.path.startswith(endpoint.path.rstrip("/") + "/")
        ) for endpoint in self._config)

    def attempted(self, attempt: str) -> URL | None:
        return self._attempts.get(attempt)

    def fetch(self, method: str, url: URL, *, channel: str = "") -> ReplayResponse:
        row = self._rows.get(url)
        safe = redacted_url(url)
        attempt = str(len(self._attempts) + 1)
        self._attempts[attempt] = url
        if evidence := current():
            attribution = {"channel": channel} if channel else {}
            evidence.record(WORLD_FETCH, url=safe, method=method, attempt=attempt,
                            declaration="declared" if row is not None else "undeclared",
                            **attribution)
        if channel == "unattributed":
            reason = "computer proxy credentials unavailable"
        elif row is not None and "unavailable" not in row:
            return _response(row, url)
        else:
            reason = row["unavailable"] if row is not None else "URL response not declared"
        if evidence:
            evidence.record(WORLD_UNAVAILABLE, service="url_world", method=method,
                            path=safe, reason=reason, fetch_attempt=attempt)
        return URL_UNAVAILABLE


def aiohttp_response(request: aiohttp.ClientRequest, response: ReplayResponse,
                     session: aiohttp.ClientSession) -> aiohttp.ClientResponse:
    """Give the client a normal response and a finite, socket-free body stream."""
    protocol = ResponseHandler(request.loop)
    result = aiohttp.ClientResponse(
        request.method, request.original_url, writer=None, continue100=None,
        timer=request._timer, request_info=request.request_info, traces=request._traces,
        loop=request.loop, session=session, stream_writer=StreamWriter(protocol, request.loop),
    )
    result.status = response.status
    try:
        result.reason = HTTPStatus(response.status).phrase
    except ValueError:
        result.reason = ""
    result.version = aiohttp.HttpVersion11
    headers = CIMultiDict(response.headers)
    headers.setdefault("Content-Length", str(len(response.body_bytes)))
    result._headers = CIMultiDictProxy(headers)
    result._raw_headers = tuple((key.encode(), value.encode()) for key, value in headers.items())
    result._raw_cookie_headers = tuple(headers.getall("Set-Cookie", ())) or None
    result.content = aiohttp.StreamReader(protocol, limit=2**16, loop=request.loop)
    if request.method != "HEAD":
        result.content.feed_data(response.body_bytes)
    result.content.feed_eof()
    return result
