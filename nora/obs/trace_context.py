"""Whose trace a process joins, and to whom it sends its own: one rule, for calls in and out."""

from __future__ import annotations

from contextvars import ContextVar
from ipaddress import ip_address

import aiohttp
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


class NoraPropagator(TraceContextTextMapPropagator):
    """The W3C trace context, sent to Nora's own services alone and joined from them alone: a
    process strangers call joins none, so no caller names its trace, adds text to it or keeps a
    request out of it. Baggage never crosses, because it holds the private evaluation mark."""

    def __init__(self, *, strangers_call: bool = False) -> None:
        self._strangers_call = strangers_call

    def extract(
        self, carrier: CarrierT, context: Context | None = None,
        getter: Getter[CarrierT] = default_getter,
    ) -> Context:
        if self._strangers_call:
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
