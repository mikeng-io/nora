"""Trace-context propagation onto calls to Nora's OWN services.

Lives in `nora.infra`, not `nora.obs`: the layer contract puts `nora.obs` above
`nora.infra`, and both the platform adapters and the infra-level social client
call the bridge. It depends on OpenTelemetry's API and the shared service-token
helper, nothing else.
"""

from __future__ import annotations

import logging

from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .service_auth import service_auth_headers

log = logging.getLogger("nora.infra.trace_propagation")

#: Select W3C propagation explicitly because the bridge expects traceparent regardless of global
#: settings.
_W3C = TraceContextTextMapPropagator()


def propagation_headers() -> dict[str, str]:
    """Send trace context only to Nora's own services because it identifies this infrastructure.
    Return {} on failure so the call can start a separate trace.
    """
    carrier: dict[str, str] = {}
    try:
        _W3C.inject(carrier)
    except Exception:  # a broken propagator must not break a send
        log.debug("trace context could not be propagated", exc_info=True)
        carrier = {}
    # The same helper is the one place a call to Nora's own bridge learns the
    # shared token, so a new call site cannot forget it.
    return {**carrier, **service_auth_headers()}
