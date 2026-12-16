"""Eval-only span content, gated to the process-local capture context."""

from __future__ import annotations

import contextvars
import dataclasses
import json
import logging
from typing import Any

from opentelemetry import baggage, trace

from nora.obs.tracing import eval_capture_enabled

log = logging.getLogger("nora.agent.eval_span")

REQUEST_PROBE = contextvars.ContextVar("request_probe", default=False)


def capture_active() -> bool:
    """Whether eval-only content may be written to the current span."""
    return (
        eval_capture_enabled()
        and baggage.get_baggage("nora.eval.capture") == "true"
        and not REQUEST_PROBE.get()
    )


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    return str(value)


def _attribute(value: Any) -> str | bool | int | float:
    if isinstance(value, (str, bool, int, float)):
        return value
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def add_eval_event(name: str, attributes: dict[str, Any]) -> None:
    """Add one eval-capture event to the current span, never load-bearing."""
    if not capture_active():
        return
    try:
        span = trace.get_current_span()
        if span.is_recording():
            span.add_event(name, {
                key: _attribute(value) for key, value in attributes.items()
                if value is not None
            })
    except Exception:
        log.debug("eval span event %s not recorded", name, exc_info=True)
