"""URL-keyed HTTP responses and redacted fetch evidence for an isolated case."""

from __future__ import annotations

import base64
import ipaddress
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from types import FrameType
from typing import Any, Protocol
from urllib.parse import urlsplit

import aiohttp
import httpx
import httpx2
from aiohttp.client_proto import ResponseHandler
from aiohttp.http_writer import StreamWriter
from aiohttp.payload import BytesPayload
from multidict import CIMultiDict, CIMultiDictProxy
from opentelemetry import trace
from opentelemetry.semconv._incubating.attributes.gen_ai_attributes import GEN_AI_TOOL_NAME
from yarl import URL

from nora.subject.eval_evidence import current

WORLD_FETCH = "world.fetch"
WORLD_UNAVAILABLE = "world.unavailable"
LINK_PREVIEW = "link_preview"
REPLY_REACTION = "post_reply_reaction"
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


def http_path_key(url: URL) -> tuple[str, str | None, int | None, str]:
    return url.scheme, url.raw_host, url.port, url.raw_path


def endpoint_field(name: str) -> bool:
    return (name in {"url", "endpoint"} or name.endswith("_url")) and not name.startswith(
        "public_")


def http_component(default: str) -> str:
    """Name the calling tool or adapter without inspecting request data or frame locals."""
    span = trace.get_current_span()
    name = getattr(span, "name", "")
    if name in {LINK_PREVIEW, REPLY_REACTION}:
        return str(name)
    attributes = getattr(span, "attributes", None) or {}
    if tool := attributes.get(GEN_AI_TOOL_NAME):
        return str(tool)
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if module.startswith("nora.") and not module.startswith("nora.subject."):
            return module
        frame = frame.f_back
    return default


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


class Outside(Protocol):
    """Answers by what stands in a request and by the test's time, where a row has one address."""

    def on(self, clock: Callable[[], datetime]) -> Outside: ...

    def answer(self, method: str, url: URL, body: bytes) -> tuple[str, dict[str, Any]] | str:
        """The answering entry and its row, or why there is none."""
        ...


class UrlWorld:
    """One opening of a case's URL set and its in-memory attempt identities."""

    def __init__(self, rows: Mapping[str, Any] | None, outside: Outside | None = None) -> None:
        #: Only declared rows make an undeclared address the case's failure; a gap of
        #: `outside` is the world's.
        self.owns_urls = rows is not None
        self._outside = outside
        self._rows = {http_url(url): (str(index), row)
                      for index, (url, row) in enumerate((rows or {}).items(), 1)}
        self._path_rows = {http_path_key(url): entry for url, entry in self._rows.items()
                           if entry[1].get("ignore_query") is True}
        # A prefix row stands for URLs minted at run time; the longest prefix wins.
        self._prefix_rows = sorted(
            ((http_path_key(url), entry) for url, entry in self._rows.items()
             if entry[1].get("path_prefix") is True),
            key=lambda row: -len(row[0][3]))
        self._attempts: dict[str, URL] = {}

    def attempted(self, attempt: str) -> URL | None:
        return self._attempts.get(attempt)

    def run_on(self, clock: Callable[[], datetime]) -> None:
        """Give an outside that came without a clock the trial's own."""
        if self._outside is not None:
            self._outside = self._outside.on(clock)

    def fetch(self, method: str, url: URL, component: str = "url_world",
              body: bytes = b"") -> ReplayResponse:
        key = http_path_key(url)
        matched = self._rows.get(url) or self._path_rows.get(key) or next(
            (entry for (*origin, prefix), entry in self._prefix_rows
             if origin == [*key[:3]] and key[3].startswith(prefix)), None)
        undeclared = "URL response not declared"
        if matched is None and self._outside is not None:
            answered = self._outside.answer(method, url, body)
            if isinstance(answered, str):
                undeclared = answered
            else:
                matched = answered
        row_id, row = matched if matched is not None else (None, None)
        safe = url.with_user(None).with_query([(key, "") for key in url.query])
        attempt = str(len(self._attempts) + 1)
        self._attempts[attempt] = url
        if evidence := current():
            evidence.record(WORLD_FETCH, url=str(safe), method=method, attempt=attempt,
                            host=url.host, component=component,
                            declaration="declared" if row is not None else "undeclared",
                            matched_row=row_id)
        if row is not None and "unavailable" not in row:
            return _response(row, url)
        reason = row["unavailable"] if row is not None else undeclared
        if evidence:
            evidence.record(WORLD_UNAVAILABLE, service="url_world", method=method,
                            path=str(safe), reason=reason, fetch_attempt=attempt,
                            host=url.host, component=component)
        return ReplayResponse(503, {}, b"external response unavailable")


def sent_bytes(request: Any) -> bytes:
    """What a client's request carries, or nothing for an upload that can be read only once."""
    if isinstance(request, aiohttp.ClientRequest):
        body = request.body
        return body.decode(errors="replace").encode() if isinstance(body, BytesPayload) else b""
    try:
        return bytes(request.content)
    except (httpx.StreamError, httpx2.StreamError):
        return b""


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
