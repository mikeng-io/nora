"""Whose trace a process joins, and to whom it sends its own: one rule, for calls in and out."""

from __future__ import annotations

from contextvars import ContextVar
from ipaddress import ip_address
from typing import Protocol

import aiohttp
from aiohttp import web
from opentelemetry.context import Context
from opentelemetry.propagators.textmap import (
    CarrierT,
    Getter,
    Setter,
    default_getter,
    default_setter,
)
from opentelemetry.trace import Span, get_current_span
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

#: Where a request holds the trace this process chose for it. No caller can write there.
CHOSEN = "nora.obs.chosen_trace"

_to_our_own: ContextVar[bool] = ContextVar("nora_request_to_our_own_service", default=False)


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
    _to_our_own.set(_is_ours(params.url.host))


class ChoosesTraces(Protocol):
    """Chooses the trace of a request, for a process strangers call."""

    def trace_for(self, request: web.Request) -> Context | None:
        """The context the request's span goes under; None gives it a trace of its own."""

    def answered(self, request: web.Request, status: int) -> None:
        """Hear how a request ended, once who sent it is known."""


class NoraPropagator(TraceContextTextMapPropagator):
    """The W3C trace context, sent to Nora's own services alone and joined from them alone: a
    process strangers call takes only the trace it chose itself. Baggage never crosses, because it
    holds the private evaluation mark."""

    def __init__(self, *, strangers_call: bool = False) -> None:
        self._strangers_call = strangers_call

    def extract(
        self, carrier: CarrierT, context: Context | None = None,
        getter: Getter[CarrierT] = default_getter,
    ) -> Context:
        if self._strangers_call:
            chosen = carrier.get(CHOSEN) if isinstance(carrier, web.BaseRequest) else None
            if isinstance(chosen, Context):
                return chosen
            return context if context is not None else Context()
        return super().extract(carrier, context, getter)

    def inject(
        self, carrier: CarrierT, context: Context | None = None,
        setter: Setter[CarrierT] = default_setter,
    ) -> None:
        """Write only for a request marked as going to our own service: other libraries inject too,
        into what a third party reads. Write nothing for a call that is not recorded, because the
        service called would then record nothing."""
        ours = _to_our_own.get()
        _to_our_own.set(False)
        calling = get_current_span(context).get_span_context()
        if ours and calling.trace_flags.sampled:
            super().inject(carrier, context, setter)
