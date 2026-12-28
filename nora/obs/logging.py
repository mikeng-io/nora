"""Emit redacted JSON lines and periodic ingest heartbeats. Every stdlib logger, ours and
third-party, renders through structlog's foreign_pre_chain; `tag_id` rides contextvars across
awaits."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

import structlog

_Processor = Any  # structlog.typing.Processor isn't exported in every version


class CredentialRedactor:
    """Redact configured values in text and bytes, including JSON string escapes."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        self._text: re.Pattern[str] | None = None
        self._bytes: re.Pattern[bytes] | None = None
        self.include(secrets)

    def include(self, secrets: Iterable[str]) -> None:
        added = {secret for secret in secrets if secret} - self._secrets
        if not added:
            return
        self._secrets.update(added)
        forms = self._secrets | {
            json.dumps(secret, ensure_ascii=ascii_only)[1:-1]
            for secret in self._secrets for ascii_only in (False, True)
        }
        pattern = "|".join(map(re.escape, sorted(forms, key=len, reverse=True)))
        self._text = re.compile(pattern)
        self._bytes = re.compile(pattern.encode())

    def __bool__(self) -> bool:
        return self._text is not None

    def redact_text(self, value: str) -> str:
        return self._text.sub("***REDACTED***", value) if self._text is not None else value

    def redact_bytes(self, value: bytes) -> bytes:
        return self._bytes.sub(b"***REDACTED***", value) if self._bytes is not None else value


class _RedactingFormatter(structlog.stdlib.ProcessorFormatter):
    """The formatter of every line, with the redactor its processors share."""

    def __init__(self, redactor: CredentialRedactor, **more: Any) -> None:
        super().__init__(**more)
        self.redactor = redactor


#: A shorter value would take ordinary words and letters out of every line.
LEAST_SECRET_CHARS = 8


def never_log(secret: str) -> None:
    """Redact `secret` in this process's log from now on, beside what the start configured."""
    if len(secret) < LEAST_SECRET_CHARS:
        return
    for handler in logging.getLogger().handlers:
        if isinstance(handler.formatter, _RedactingFormatter):
            handler.formatter.redactor.include([secret])


def _make_redactor(redactor: CredentialRedactor) -> _Processor:
    """Redact configured secrets across messages, formatted exceptions and extra fields."""

    def redact(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        if not redactor:
            return event_dict
        for key, value in list(event_dict.items()):
            text = value if isinstance(value, str) else str(value)
            clean = redactor.redact_text(text)
            if clean != text:
                event_dict[key] = clean
        return event_dict

    return redact


def _timestamp(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """RFC 3339, UTC, with milliseconds."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds")
    event_dict["timestamp"] = now.replace("+00:00", "Z")
    return event_dict


def _named(service: str) -> _Processor:
    """State on each line which process of which agent wrote it, as its spans do."""
    told = re.search(r"(?:^|,)\s*service\.namespace=([^,]+)",
                     os.environ.get("OTEL_RESOURCE_ATTRIBUTES", ""))
    agent = {"service.namespace": unquote(told[1].strip())} if told else {}

    def name(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        return {**event_dict, "service.name": service, **agent}

    return name


# Use numeric OTel severity because alphabetical level order does not reflect urgency. Each level
# emits its band's base; `level` stays for human greps and saved queries.
SEVERITY_NUMBERS: dict[str, int] = {
    "DEBUG": 5,
    "INFO": 9,
    "WARNING": 13,
    "ERROR": 17,
    "CRITICAL": 21,
}


def _severity_number(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """Omit unmapped severity instead of inventing a rank."""
    number = SEVERITY_NUMBERS.get(str(event_dict.get("level", "")).upper())
    if number is not None:
        event_dict["severity_number"] = number
    return event_dict


def _exception_fields(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """Extract OTel fields and keep the original traceback for saved log searches."""
    blob = event_dict.get("exception")
    if not isinstance(blob, str) or not blob:
        return event_dict
    event_dict["exception.stacktrace"] = blob
    # Accept a final type with or without a message. Leave both fields unset for unrecognized
    # formats.
    last = next((ln for ln in reversed(blob.splitlines()) if ln.strip()), "")
    head, sep, tail = last.partition(":")
    if head and not head.startswith((" ", "\t")):
        event_dict["exception.type"] = head.strip()
        if sep:
            event_dict["exception.message"] = tail.strip()
    return event_dict


def _uppercase_level(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    # structlog.stdlib.add_log_level renders "info"/"error"/...; the output
    # is uppercase ("INFO"/"ERROR"/...) because docs/operations/runbook.md's saved queries
    # use that casing.
    if "level" in event_dict:
        event_dict["level"] = str(event_dict["level"]).upper()
    return event_dict


def bind_tag_id(tag_id: str) -> None:
    """Every log line emitted while this is bound carries `tag_id` — cleared
    at the end of the tag by `clear_tag_id`."""
    structlog.contextvars.bind_contextvars(tag_id=tag_id)


def current_tag_id() -> str:
    """Return the context-bound tag or an empty string when no tag is bound."""
    value = structlog.contextvars.get_contextvars().get("tag_id")
    return value if isinstance(value, str) else ""


def clear_tag_id() -> None:
    structlog.contextvars.clear_contextvars()


def _trace_ids(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """Attach IDs only for a live span so logs can join real traces."""
    from nora.obs.tracing import current_span_ids

    trace_id, span_id = current_span_ids()
    if trace_id:
        event_dict["trace_id"] = trace_id
        event_dict["span_id"] = span_id
    return event_dict


def _shared_processors(service: str, redactor: CredentialRedactor) -> list[_Processor]:
    redact = _make_redactor(redactor)
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        _uppercase_level,
        _trace_ids,
        structlog.stdlib.ExtraAdder(),
        _timestamp,
        _named(service),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        # The exception's text is split after format_exc_info made it, and redacted before that too:
        # the last line of a secret of many lines is no longer that secret.
        redact,
        _exception_fields,
        _severity_number,
        redact,
    ]


#: A URL's query string, up to the next space or quote: where a signed link
#: carries its signature and a provider may carry a key.
_QUERY = re.compile(r"(https?://[^\s?\"']+)\?[^\s\"']*")


class _DropUrlQueries(logging.Filter):
    """Strip query strings on the HTTP clients' loggers so every handler gets a clean record.
    Signed URLs grant access to anyone who reads the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _QUERY.sub(r"\1", str(a)) if "?" in str(a) else a for a in record.args
            )
        elif isinstance(record.msg, str):
            record.msg = _QUERY.sub(r"\1", record.msg)
        return True


def drop_http_client_url_queries() -> None:
    """Install `_DropUrlQueries` on the loggers that write a line for each request, once however
    often it is called."""
    for name in ("httpx", "httpx2"):
        target = logging.getLogger(name)
        if not any(isinstance(f, _DropUrlQueries) for f in target.filters):
            target.addFilter(_DropUrlQueries())


#: SDK loggers whose DEBUG lines print whole signed AWS requests: headers, sign-in and words.
_NEVER_DEBUG = ("botocore", "strands.models.bedrock")


def setup_logging(*, service: str, level: str, format: str, secrets: list[str]) -> None:
    """Write every line as the record docs/design/obs/README.md describes under "What a log line
    is"."""
    # `format` mirrors LoggingConfig.format. Only JSON exists, so it is a
    # validated precondition rather than an accepted-and-ignored parameter:
    # anything but "json" raises instead of silently doing nothing.
    if format != "json":
        raise ValueError(f"unsupported obs.logging.format: {format!r} (only 'json' exists)")

    redactor = CredentialRedactor(secrets)
    shared = _shared_processors(service, redactor)
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = _RedactingFormatter(
        redactor,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.EventRenamer("message"),
            structlog.processors.JSONRenderer(),
        ],
        foreign_pre_chain=shared,
    )

    root = logging.getLogger()
    root.setLevel(level)
    for name in _NEVER_DEBUG:
        logging.getLogger(name).setLevel(max(root.level, logging.INFO))
    for h in root.handlers[:]:
        root.removeHandler(h)
        h.close()
    # Use standard output so container logs capture events without separate file rotation; stdout,
    # not the stderr default, because these are events, not diagnostics.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    drop_http_client_url_queries()


async def heartbeat(metrics: Any, *, interval: float = 60.0) -> None:
    """Log moving ingest counters at INFO and idle heartbeats at DEBUG. An idle process logs
    nothing at the default level, so use /health to tell idle from dead."""
    log = logging.getLogger("nora.heartbeat")
    previous: tuple[Any, ...] | None = None
    while True:
        await asyncio.sleep(interval)
        counters = {
            "messages_total": metrics.get("nora_messages_total"),
            "tags_total": metrics.get("nora_tags_total"),
        }
        current = tuple(counters.values())
        # First beat is INFO whatever it says: it is the one that records where
        # the counters STARTED, which is what makes every later delta readable.
        moved = previous is None or current != previous
        previous = current
        log.log(logging.INFO if moved else logging.DEBUG, "heartbeat", extra=counters)
