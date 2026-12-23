"""What a library's span may hold when it leaves the process: which call it was, how long it took
and how it ended, never a value that was in it. Nora's own spans lose only the values a database
error quotes, and those of the model calls pass unchanged."""

from __future__ import annotations

import re
from collections.abc import Sequence
from contextvars import ContextVar
from ipaddress import ip_address
from typing import Any

import aiohttp
import yarl
from opentelemetry.context import Context
from opentelemetry.propagators.textmap import CarrierT, Setter, default_setter
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Span, Status, get_current_span
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_LIBRARIES = "opentelemetry.instrumentation."
_OURS = "nora"
_DATABASE_ERRORS = ("sqlalchemy.exc.", "asyncpg.exceptions.")

#: The path segments of the services Nora calls that name a route. Any other one may be an
#: account, a room or a credential, so it is masked.
_ROUTE_WORDS = frozenset((
    "@me", "accounts", "actions", "admin", "api", "attachments", "audio", "batch", "channels",
    "check", "code", "comments", "edits", "embedding", "events", "faces", "fetch", "generations",
    "getMe", "getUpdates", "guilds", "health", "identities", "images", "intake", "introspect",
    "members", "memberships", "messages", "music", "oauth2", "posts", "props", "put", "react",
    "reactions", "read", "reads", "recovery", "refresh", "relation-tuples", "releases", "rpc",
    "search", "self", "send", "sendMessage", "sessions", "speech", "status", "stream", "threads",
    "token", "tokenize", "transcriptions", "users", "voice", "whoami",
))
_VERSION = re.compile(r"v\d{1,2}")

_STATEMENTS = ("db.statement", "db.query.text")
#: Quoted text, dollar-quoted text and long numbers. A placeholder such as `$1` stays.
_LITERAL = re.compile(r"'(?:[^']|'')*'|\$([A-Za-z_]\w*|)\$.*?\$\1\$|\b\d{5,}\b", re.DOTALL)

_to_a_third_party: ContextVar[bool] = ContextVar("nora_request_to_a_third_party", default=False)


def route_of(url: yarl.URL) -> str:
    """Answer the scheme, host, port and route of an address, without user, query or fragment."""
    route = "/".join(
        part if not part or part in _ROUTE_WORDS or _VERSION.fullmatch(part) else "*"
        for part in url.raw_path.split("/"))
    return f"{url.origin()}{route}"


def _is_ours(host: str | None) -> bool:
    """Whether a host is on this deployment's own network: a third party has a public name."""
    if not host:
        return False
    try:
        return not ip_address(host).is_global
    except ValueError:
        return "." not in host or host == "host.docker.internal"


def note_destination(_span: Span, params: aiohttp.TraceRequestStartParams) -> None:
    """Tell the propagator whose service the request goes to. The aiohttp instrumentor calls this
    directly before it injects."""
    _to_a_third_party.set(not _is_ours(params.url.host))


class OwnServicesPropagator(TraceContextTextMapPropagator):
    """The W3C trace context, kept from every request to a third party. The context of a call that
    is not recorded stays here too, because the service called would then record nothing."""

    def inject(
        self, carrier: CarrierT, context: Context | None = None,
        setter: Setter[CarrierT] = default_setter,
    ) -> None:
        withheld = _to_a_third_party.get()
        _to_a_third_party.set(False)
        calling = get_current_span(context).get_span_context()
        if not withheld and calling.trace_flags.sampled:
            super().inject(carrier, context, setter)


def _type_only(event: Event) -> Event:
    """Keep an error's type: its text quotes the row, the key or the address it met."""
    kept = {k: v for k, v in (event.attributes or {}).items() if k == "exception.type"}
    return Event(event.name, kept, event.timestamp)


def _without_the_row(event: Event) -> Event:
    """Keep the type and first line of an error a database error is behind, up to what it quotes."""
    told = dict(event.attributes or {})
    if not any(name in f"{told.get('exception.type')} {told.get('exception.stacktrace')}"
               for name in _DATABASE_ERRORS):
        return event
    first = str(told.get("exception.message", "")).partition("\n")[0]
    told["exception.message"] = _LITERAL.sub("?", first.partition(": ")[0])
    told.pop("exception.stacktrace", None)
    return Event(event.name, told, event.timestamp)


def _without_values(span: ReadableSpan) -> ReadableSpan:
    """Answer the span as it may leave."""
    scope = span.instrumentation_scope
    name = scope.name if scope is not None else ""
    attributes: dict[str, Any] = dict(span.attributes or {})
    status = span.status
    if name.startswith(_LIBRARIES):
        for key in _STATEMENTS:
            if key in attributes:
                attributes[key] = _LITERAL.sub("?", str(attributes[key]))
        events = [_type_only(event) for event in span.events]
        status = Status(status.status_code)
    elif name.startswith(_OURS) and span.events:
        events = [_without_the_row(event) for event in span.events]
    else:
        return span
    return ReadableSpan(
        name=span.name, context=span.context, parent=span.parent, resource=span.resource,
        attributes=attributes, events=events, links=span.links, kind=span.kind, status=status,
        start_time=span.start_time, end_time=span.end_time, instrumentation_scope=scope)


class ValueFreeExporter(SpanExporter):
    """Hand spans to the real exporter once the libraries' own hold no value."""

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._exporter.export([_without_values(span) for span in spans])

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)
