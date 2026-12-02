"""Process-local custody for evaluation evidence."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import baggage
from opentelemetry import context as otel_context
from opentelemetry.context import Context

log = logging.getLogger(__name__)

# Private, process-local context; never propagated as network baggage.
EVAL_EVIDENCE_KEY = "nora.eval.evidence"
EVAL_CAPTURE_BAGGAGE = "nora.eval.capture"


def eval_capture_enabled() -> bool:
    return callable(otel_context.get_value(EVAL_EVIDENCE_KEY))


def record_eval_event(name: str, attributes: dict[str, str]) -> None:
    """Keep eval content only in the private process-local recorder."""
    evidence = otel_context.get_value(EVAL_EVIDENCE_KEY)
    if callable(evidence):
        evidence("event", name=name, attributes=attributes)


@contextmanager
def attach_evidence(carrier: Context | None) -> Iterator[None]:
    """Replace trace parenting while retaining local evaluation custody.

    `None` starts a new trace. Only the private recorder and its capture
    marker follow the owned work; other ambient trace/baggage stays detached.
    Tracing failures never skip the caller's lock-release or cleanup.
    """
    token = None
    try:
        selected = carrier if carrier is not None else Context()
        evidence = otel_context.get_value(EVAL_EVIDENCE_KEY)
        if callable(evidence):
            selected = otel_context.set_value(EVAL_EVIDENCE_KEY, evidence, selected)
            selected = baggage.set_baggage(EVAL_CAPTURE_BAGGAGE, "true", context=selected)
        token = otel_context.attach(selected)
    except Exception:
        log.debug("trace context could not be attached; running as inherited",
                  exc_info=True)
    try:
        yield
    finally:
        if token is not None:
            try:
                otel_context.detach(token)
            except Exception:
                log.debug("trace context could not be detached", exc_info=True)
