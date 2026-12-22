"""Group exceptions without capturing locals. Leave tracing to Langfuse because a second pipeline
would assign incompatible IDs. Sentry needs a release to identify new errors since deployment.
Failures returned as unavailable remain visible through counters. Never load-bearing: a missing
DSN, unreachable Sentry or failed import costs only error reporting."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nora.secret import resolve

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import SpanProcessor

log = logging.getLogger("nora.errors")

_REQUEST_FACTS = ("http.method", "method", "http.response.status_code", "status_code", "reason")


def otel_span_processor() -> SpanProcessor | None:
    """Attach the span processor to our provider because OTel instrumentation alone lets sentry-sdk
    2.44.0 assign an unrelated trace ID. None when the SDK is absent, uninitialised or not
    otel-instrumented."""
    try:
        import sentry_sdk
        from sentry_sdk.integrations.opentelemetry import SentrySpanProcessor
    except ImportError:
        return None
    try:
        options = getattr(sentry_sdk.get_client(), "options", None) or {}
        if options.get("instrumenter") != "otel":
            return None
        return SentrySpanProcessor()
    except Exception:
        log.debug("sentry: otel span processor not attached", exc_info=True)
        return None


def _without_address(crumb: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    """An outgoing request's address can hold what somebody typed, so only its outcome is kept."""
    if crumb.get("type") == "http" or crumb.get("category") == "httplib":
        data = crumb.get("data") or {}
        return {**crumb, "message": None,
                "data": {k: data[k] for k in _REQUEST_FACTS if k in data}}
    return crumb


def setup_errors(
    *,
    enabled: bool,
    dsn_env: str,
    environment: str = "",
    release: str = "",
    credentials: dict[str, str] | None = None,
) -> bool:
    """Report enablement and its reason on every exit. Name the DSN environment variable in config
    so the credential stays outside it. An empty or missing value disables capture."""
    if not enabled:
        return False
    values = resolve(Path("secret.toml")) if credentials is None else credentials
    dsn = values.get(dsn_env, "").strip()
    if not dsn:
        log.info("sentry: %s is unset; error reporting is off", dsn_env)
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        # `sentry` is an optional extra; not installed is a deployment choice,
        # not a crash. Narrow on purpose: an SDK that is present but broken on
        # import should be loud.
        log.warning("sentry: sentry_sdk is not installed; error reporting is off")
        return False
    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=environment or "unknown",
            release=release or None,
            # Capture errors only.
            traces_sample_rate=0.0,
            # Take trace context from the OTel provider rather than Sentry's
            # own: error events then carry the SAME trace_id/span_id the span
            # exported to the collector — one tracing pipeline, one id space.
            instrumenter="otel",
            # `event_level=ERROR` turns `log.exception` sites into Sentry
            # issues; `level=WARNING` is the BREADCRUMB floor, so an issue
            # arrives with the warnings that led to it.
            integrations=[
                LoggingIntegration(level=logging.WARNING, event_level=logging.ERROR),
            ],
            # Disable auto-enabled integrations: one whose optional dependency is absent makes
            # `init` raise and takes the reporter down. The one needed is passed explicitly.
            auto_enabling_integrations=False,
            # Disable frame locals separately because the SDK includes them even with default PII
            # disabled.
            include_local_variables=False,
            send_default_pii=False,
            before_breadcrumb=_without_address,
            attach_stacktrace=True,
        )
    except Exception:
        log.warning("sentry: init failed; error reporting is off", exc_info=True)
        return False
    log.info("sentry: error reporting on (environment=%s)", environment or "unknown")
    return True
