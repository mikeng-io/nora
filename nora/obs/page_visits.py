"""Turns what a page of the web app told of one visit into spans of the service `portal`. The door's
own spans of the same requests stand under them, by the ids the page gave each request."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
from opentelemetry.sdk.trace import Event, RandomIdGenerator, ReadableSpan, Span
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

_SCOPE = InstrumentationScope("nora.page_visits")
#: A request that starts within this many seconds of another's end is taken to have waited for it.
#: The page cannot tell. Later than this, a timer or a person is the likelier cause.
_FOLLOWS_SECONDS = 0.1


def waited_for(requests: Sequence[Mapping[str, Any]]) -> list[int | None]:
    """For each request, which other one it seems to have waited for: the last that ended just
    before it started. None where none did."""
    found: list[int | None] = []
    for request in requests:
        start = request["start_seconds"]
        before = [(other["end_seconds"], at) for at, other in enumerate(requests)
                  if other["end_seconds"] is not None and other["start_seconds"] < start
                  and 0 <= start - other["end_seconds"] <= _FOLLOWS_SECONDS]
        found.append(max(before)[1] if before else None)
    return found


def _step(at: int, after: Sequence[int | None]) -> int:
    """A request's place in its chain of waiting, from 1; each one before it started earlier."""
    before = after[at]
    return 1 if before is None else 1 + _step(before, after)


def _ns(seconds: float) -> int:
    return round(seconds * 1000) * 1_000_000


def page_visit_spans(
    visit: Mapping[str, Any], *, trace_id: int, now: int, resource: Resource,
) -> list[ReadableSpan]:
    """The page's span and those under it. The page's times count from its own start and are placed
    by `now`, when the report came in, in ns: the clock of a device may be wrong."""
    opened = now - _ns(visit["sent_seconds"])
    new_id = RandomIdGenerator().generate_span_id

    def context(span_id: int) -> SpanContext:
        return SpanContext(trace_id, span_id, is_remote=False,
                           trace_flags=TraceFlags(TraceFlags.SAMPLED))

    def span(name: str, of: SpanContext, start: float, end: float, **more: Any) -> ReadableSpan:
        return ReadableSpan(
            name, context=of, resource=resource, instrumentation_scope=_SCOPE,
            start_time=opened + _ns(start),
            end_time=opened + _ns(max(start, end)), **more)

    page = context(int(visit["span"], 16))
    requests, load = visit["requests"], visit["load"]
    after = waited_for(requests)
    steps = [_step(at, after) for at in range(len(requests))]
    data = min((r["end_seconds"] for r in requests
                if r["end_seconds"] is not None and r["status"] == 200), default=None)
    found = {"drawn": visit["drawn_seconds"], "first_data": data}
    if load is not None:
        found |= {"first_paint": load["paint_seconds"], "html": load["html_seconds"],
                  "script": load["script_seconds"]}
    moments = {name: at for name, at in found.items() if at is not None}
    spans = [span(
        f"page {visit['page']}", page, 0, visit["length_seconds"],
        attributes={
            "nora.page.pattern": visit["page"], "nora.page.ended": visit["ended"],
            "nora.page.first_load": load is not None,
            "nora.page.requests": len(requests) + visit["more"],
            "nora.page.steps": max(steps, default=0),
            **{f"nora.page.{name}_ms": round(at * 1000) for name, at in moments.items()}},
        events=[Event(name.replace("_", " "), timestamp=opened + _ns(at))
                for name, at in moments.items()])]
    if load is not None:
        html, script = load["html_seconds"], load["script_seconds"]
        spans += [span("load html", context(new_id()), 0, html, parent=page),
                  span("load script", context(new_id()), html, script, parent=page)]
    for request, before, step in zip(requests, after, steps, strict=True):
        start, answered = request["start_seconds"], request["answered_seconds"]
        end, status = request["end_seconds"], request["status"]
        if end is None:
            end = visit["length_seconds"] if answered is None else answered
        told = {"http.method": request["method"], "http.route": request["route"],
                "nora.page.request": request["ended"], "nora.page.step": step}
        if status is not None:
            told["http.status_code"] = status
        if answered is not None:
            told["nora.page.wait_ms"] = max(0, round((answered - start) * 1000))
        if before is not None:
            told["nora.page.waited_for"] = requests[before]["route"]
        failed = request["ended"] == "failed" or (status is not None and status >= 400)
        spans.append(span(
            f"{request['method']} {request['route']}", context(int(request["span"], 16)),
            start, end, parent=page, kind=SpanKind.CLIENT, attributes=told,
            status=Status(StatusCode.ERROR if failed else StatusCode.UNSET)))
    return spans


def record_page_visit(visit: Mapping[str, Any]) -> None:
    """Hand a visit's spans to where this request's own span goes, in its trace. Outside a recorded
    request, as when tracing is off, it is let go."""
    here = trace.get_current_span()
    if not isinstance(here, Span) or here.start_time is None:
        return
    resource = here.resource.merge(
        Resource({SERVICE_NAME: "portal", SERVICE_VERSION: visit["release"]}))
    for made in page_visit_spans(visit, trace_id=here.get_span_context().trace_id,
                                 now=here.start_time, resource=resource):
        # A tracer would give each span an id of its own, and the door's stand under these.
        here._span_processor.on_end(made)
