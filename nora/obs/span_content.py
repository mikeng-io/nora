"""What a span may carry when it leaves the process. A library's says which call it was, how long
it took and how it ended, never a value that was in it. Nora's own spans lose only what an error
of the database, Redis or an HTTP client quotes, and those of the model calls pass unchanged. That
is for the operator's own collector: `strangers_call` takes the words out of every event."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import yarl
from aiohttp import web
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status

_LIBRARIES = "opentelemetry.instrumentation."
_OURS = "nora"
_DATABASE_ERRORS = ("sqlalchemy.exc.", "asyncpg.exceptions.")
#: Their text quotes a whole address, credentials included, or a key.
_ADDRESS_ERRORS = (
    "aiohttp.client_exceptions.", "aiohttp.http_exceptions.", "redis.exceptions.", "httpx.",
    "httpx2.", "urllib3.exceptions.", "botocore.exceptions.",
)

#: The path segments of the services Nora calls that name a route. Any other one may be an
#: account, a room or a credential, so it is masked.
_ROUTE_WORDS = frozenset((
    "@me", "accounts", "actions", "admin", "allplaces", "api", "attachments", "audio", "batch",
    "channels", "chat", "check", "circles", "code", "comments", "completions", "edits",
    "embedding", "embeddings", "events", "faces", "fetch", "files", "generations", "getMe",
    "getUpdates", "guilds", "health", "identities", "images", "intake", "introspect", "members",
    "memberships", "messages", "music", "oauth2", "posts", "props", "put", "react", "reactions",
    "read", "reads", "recovery", "refresh", "relation-tuples", "releases", "request", "rerank",
    "responses", "rpc", "search", "self", "send", "sendMessage", "sessions", "speech", "status",
    "stream", "threads", "token", "tokenize", "transcriptions", "users", "voice", "whoami",
))
_VERSION = re.compile(r"v\d{1,2}")

_STATEMENTS = ("db.statement", "db.query.text")
_ADDRESSES = ("http.url", "url.full")
_PARTS_OF_AN_ADDRESS = ("http.target", "url.path", "url.query")
#: Quoted text, dollar-quoted text and long numbers. A placeholder such as `$1` stays.
_LITERAL = re.compile(r"'(?:[^']|'')*'|\$([A-Za-z_]\w*|)\$.*?\$\1\$|\b\d{5,}\b", re.DOTALL)


def route_of(url: yarl.URL) -> str:
    """Answer the scheme, host, port and route of an address, without user, query or fragment."""
    route = "/".join(
        part if not part or part in _ROUTE_WORDS or _VERSION.fullmatch(part) else "*"
        for part in url.raw_path.split("/"))
    return f"{url.origin()}{route}"


def _call_named(name: str, attributes: dict[str, Any]) -> str:
    """Tell a call out by its host and route, and answer the span's name with the route in it."""
    for key in _ADDRESSES:
        if key not in attributes:
            continue
        try:
            url = yarl.URL(str(attributes[key]))
            told = yarl.URL(route_of(url))
        except ValueError:
            attributes[key] = "*"
            continue
        attributes |= {key: str(told), "url.template": told.path,
                       "server.address": url.host or "", "server.port": url.port or 0}
        name = f"{name.partition(' ')[0]} {told.path}"
    for key in _PARTS_OF_AN_ADDRESS:
        attributes.pop(key, None)
    return name


def request_as_told(request: web.Request) -> web.Request:
    """A request that came in, as its route template, this server's own address and the headers
    that name a trace. The rest is a caller's own words, which may hold anything."""
    resource = getattr(request.match_info.route, "resource", None)
    route = resource.canonical if resource is not None else "/{unmatched}"
    # Without a `Host` header aiohttp names the address the request arrived on.
    told = request.clone(
        rel_url=type(request.rel_url).build(path=route, encoded=True),
        headers={name: request.headers[name] for name in ("traceparent", "tracestate")
                 if name in request.headers})
    # aiohttp clears this on its own request alone; here it would hold a broken-off answer.
    told._task = None  # type: ignore[assignment]
    return told


def _type_only(event: Event) -> Event:
    """Keep an error's type: its text quotes the row, the key or the address it met."""
    kept = {k: v for k, v in (event.attributes or {}).items() if k == "exception.type"}
    return Event(event.name, kept, event.timestamp)


def _without_quotes(event: Event) -> Event:
    """Keep a database error's first line up to what it quotes, an address error's type only."""
    told = dict(event.attributes or {})
    # The stack names the errors behind this one, whose words it may repeat.
    behind = f"{told.get('exception.type')} {told.get('exception.stacktrace')}"
    if any(name in behind for name in _ADDRESS_ERRORS):
        return _type_only(event)
    if not any(name in behind for name in _DATABASE_ERRORS):
        return event
    first = str(told.get("exception.message", "")).partition("\n")[0]
    told["exception.message"] = _LITERAL.sub("?", first.partition(": ")[0])
    told.pop("exception.stacktrace", None)
    return Event(event.name, told, event.timestamp)


def _without_values(span: ReadableSpan, *, strangers_call: bool) -> ReadableSpan:
    """Answer the span as it may leave."""
    scope = span.instrumentation_scope
    opened_by, name = scope.name if scope is not None else "", span.name
    library = opened_by.startswith(_LIBRARIES)
    if not (library or strangers_call or (opened_by.startswith(_OURS) and span.events)):
        return span
    attributes: dict[str, Any] = dict(span.attributes or {})
    events, status = [_without_quotes(event) for event in span.events], span.status
    # A span left by an error may say its text again as its status.
    dropped = [str((event.attributes or {}).get("exception.message", ""))
               for told, event in zip(events, span.events, strict=True) if told is not event]
    if any(text and text in (status.description or "") for text in dropped):
        status = Status(status.status_code)
    if library or strangers_call:
        events, status = [_type_only(event) for event in span.events], Status(status.status_code)
    if library:
        for key in _STATEMENTS:
            if key in attributes:
                attributes[key] = _LITERAL.sub("?", str(attributes[key]))
        if span.kind is SpanKind.CLIENT:
            name = _call_named(name, attributes)
    return ReadableSpan(
        name=name, context=span.context, parent=span.parent, resource=span.resource,
        attributes=attributes, events=events, links=span.links, kind=span.kind, status=status,
        start_time=span.start_time, end_time=span.end_time, instrumentation_scope=scope)


class ValueFreeExporter(SpanExporter):
    """Hand spans to the real exporter as they may leave. With `strangers_call` no event
    keeps its words: an error's can quote a request, and a model call's hold the room's."""

    def __init__(self, exporter: SpanExporter, *, strangers_call: bool = False) -> None:
        self._exporter, self._strangers_call = exporter, strangers_call

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._exporter.export(
            [_without_values(span, strangers_call=self._strangers_call) for span in spans])

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)
