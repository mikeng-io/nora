"""JSON-line logging with secret redaction and a periodic heartbeat."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from collections.abc import Iterable
from typing import Any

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


def _make_redactor(secrets: list[str]) -> _Processor:
    """Redacts every configured secret from every value in the event dict — the message, the
    formatted exception text, and any extra field a call site attaches (`extra={...}`),
    for however many secrets `setup_logging` is given."""
    redactor = CredentialRedactor(secrets)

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


#: OpenTelemetry's SeverityNumber, by stdlib level name.
#:
#: Map uppercase stdlib levels to the base of each OTel severity band.
#: Keep `level` for human searches; machines filter on `severity_number`.
SEVERITY_NUMBERS: dict[str, int] = {
    "DEBUG": 5,
    "INFO": 9,
    "WARNING": 13,
    "ERROR": 17,
    "CRITICAL": 21,
}


def _severity_number(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """`severity_number` beside `level`, when the level is one we map."""
    number = SEVERITY_NUMBERS.get(str(event_dict.get("level", "")).upper())
    if number is not None:
        event_dict["severity_number"] = number
    return event_dict


def _exception_fields(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """Split the formatted traceback into OTel's three exception fields."""
    blob = event_dict.get("exception")
    if not isinstance(blob, str) or not blob:
        return event_dict
    event_dict["exception.stacktrace"] = blob
    # The last non-empty line of a traceback is `Type: message`, or a bare
    # `Type` for an exception raised with no arguments. Anything else — a
    # traceback whose formatting we do not recognise — sets neither field
    # rather than half-parsing one.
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
    """The tag bound by `bind_tag_id` in this context, or `""` when none is."""
    value = structlog.contextvars.get_contextvars().get("tag_id")
    return value if isinstance(value, str) else ""


def clear_tag_id() -> None:
    structlog.contextvars.clear_contextvars()


def _trace_ids(_logger: Any, _method_name: str, event_dict: dict[str, Any]) -> dict:
    """`trace_id`/`span_id` of the live OTel span, when there is one."""
    from nora.obs.tracing import current_span_ids

    trace_id, span_id = current_span_ids()
    if trace_id:
        event_dict["trace_id"] = trace_id
        event_dict["span_id"] = span_id
    return event_dict


def _shared_processors(secrets: list[str]) -> list[_Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        _uppercase_level,
        _trace_ids,
        structlog.stdlib.ExtraAdder(),
        # RFC 3339: `ts` is machine-read (a log store windows and sorts on it),
        # so it must carry a UTC offset rather than a naive timestamp.
        # `utc=True` means the value IS UTC, so the literal `Z` in the format
        # is the correct offset marker.
        structlog.processors.TimeStamper(fmt="%Y-%m-%dT%H:%M:%SZ", utc=True, key="ts"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        # AFTER `format_exc_info`, which CREATES the `exception` blob this
        # splits: ordered before it, the key does not exist yet and the three
        # fields are silently never written
        # (`test_the_split_runs_after_the_traceback_is_formatted`).
        #
        # Its position relative to the redactor does not matter: the redactor
        # walks every key, so it rewrites derived fields that carry a secret,
        # and fields copied from an already-redacted blob are clean.
        _exception_fields,
        _severity_number,
        _make_redactor(secrets),
    ]


#: A URL's query string, up to the next space or quote: where a signed link
#: carries its signature and a provider may carry a key.
_QUERY = re.compile(r"(https?://[^\s?\"']+)\?[^\s\"']*")


class _DropUrlQueries(logging.Filter):
    """Removes the query string from every URL `httpx` logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _QUERY.sub(r"\1", str(a)) if "?" in str(a) else a for a in record.args
            )
        elif isinstance(record.msg, str):
            record.msg = _QUERY.sub(r"\1", record.msg)
        return True


def drop_http_client_url_queries() -> None:
    """Install `_DropUrlQueries` on the `httpx` logger, once however often it is called."""
    target = logging.getLogger("httpx")
    if not any(isinstance(f, _DropUrlQueries) for f in target.filters):
        target.addFilter(_DropUrlQueries())


def setup_logging(*, level: str, format: str, secrets: list[str]) -> None:
    # `format` mirrors LoggingConfig.format. Only JSON exists, so it is a
    # validated precondition rather than an accepted-and-ignored parameter:
    # anything but "json" raises instead of silently doing nothing.
    if format != "json":
        raise ValueError(f"unsupported obs.logging.format: {format!r} (only 'json' exists)")

    shared = _shared_processors(secrets)
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.EventRenamer("message"),
            structlog.processors.JSONRenderer(),
        ],
        foreign_pre_chain=shared,
    )

    root = logging.getLogger()
    root.setLevel(level)
    for h in root.handlers[:]:
        root.removeHandler(h)
        h.close()
    # STDOUT, not a file: the process runs in a container, so
    # `docker compose logs nora` must show the events, and a file would need
    # its own rotation. Unprompted paths (a participation determination, a
    # proactive decline) have nobody waiting, so the log line IS the evidence.
    #
    # `sys.stdout` explicitly, not the `StreamHandler` default of stderr: these
    # are events, not diagnostics, and the compose `json-file` driver captures
    # both the same way only if you never want to tell them apart.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root.addHandler(handler)
    drop_http_client_url_queries()


async def heartbeat(metrics: Any, *, interval: float = 60.0) -> None:
    """Ingest counters every `interval` seconds until cancelled — **INFO when they MOVED,
    DEBUG when they did not.**"""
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
