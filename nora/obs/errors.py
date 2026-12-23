"""Group exceptions without capturing locals. Leave tracing to Langfuse because a second pipeline
would assign incompatible IDs. Sentry needs a release to identify new errors since deployment.
Failures returned as unavailable remain visible through counters. Never load-bearing: a missing
DSN, unreachable Sentry or failed import costs only error reporting.

An error leaves as its kind, its place in the code and the log line's own wording. The values put
into that wording and an exception's own text stay here, in the log under the same trace id: they
can hold what somebody wrote, as when Postgres quotes the row it refused."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nora.secret import resolve

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import SpanProcessor

log = logging.getLogger("nora.errors")

#: A value that only names a kind of error, as in `error=%s` with `type(exc).__name__`.
_KIND = re.compile(r"[A-Z][A-Za-z]{0,60}(Error|Exception|Timeout|Interrupt|Exit)")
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


def _shown(value: object) -> str:
    kind = type(value).__name__ if isinstance(value, BaseException) else str(value)
    return kind if _KIND.fullmatch(kind) else "…"


def _own_wording(record: logging.LogRecord) -> str:
    """What Nora's code itself says in a log line; of a library's line, only the logger's name."""
    # A library may have put values into its wording already, as asyncio does for a lost task.
    if record.name.partition(".")[0] != "nora" or not isinstance(record.msg, str):
        return f"a line of {record.name}"
    if not isinstance(record.args, tuple) or not record.args:
        return record.msg
    try:
        return record.msg % tuple(map(_shown, record.args))
    except (TypeError, ValueError):  # a number was wanted, as for `%d`
        return record.msg


def _plain_crumb(crumb: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
    """A step before the error, without a value. A request keeps only its outcome."""
    names = ("type", "category", "level", "timestamp")
    kept: dict[str, Any] = {k: crumb[k] for k in names if k in crumb}
    record = hint.get("log_record")
    if record is not None:
        return {**kept, "message": _own_wording(record)}
    data = crumb.get("data") or {}
    return {**kept, "data": {k: data[k] for k in _REQUEST_FACTS if k in data}}


def _plain_event(event: Any, hint: dict[str, Any]) -> Any:
    """The error without a value. If this raises, the SDK drops the event."""
    plain = {k: v for k, v in event.items() if k not in ("extra", "logentry", "message")}
    for thrown in (plain.get("exception") or {}).get("values") or ():
        thrown.pop("value", None)
    record = hint.get("log_record")
    if record is not None:
        plain["logentry"] = {"message": _own_wording(record)}
    return plain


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
            before_breadcrumb=_plain_crumb,
            before_send=_plain_event,
            attach_stacktrace=True,
        )
    except Exception:
        log.warning("sentry: init failed; error reporting is off", exc_info=True)
        return False
    log.info("sentry: error reporting on (environment=%s)", environment or "unknown")
    return True
