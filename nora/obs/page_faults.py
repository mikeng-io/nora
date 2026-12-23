"""Passes page faults, the web app's crash reports, on to Sentry.

They go through a client of their own. Nothing is switched on for the process: no integration, no
captured log line, and no scope that could hold a request, a breadcrumb or a trace.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sentry_sdk.client import Client

log = logging.getLogger("nora.errors")

#: How many wait to be sent; one more is dropped, so a flood never grows in memory.
WAITING = 30
#: How long a stop waits for those still to be sent, in seconds.
CLOSE_SECONDS = 1.0

_TAGS = ("caught_by", "page", "browser", "browser_version", "language", "online")
#: All that may leave. The SDK adds more by itself, such as the host's name.
_FIELDS = frozenset({"event_id", "timestamp", "platform", "level", "environment", "release",
                     "exception", "tags", "sdk"})


def _only_ours(event: Any, _hint: Any) -> Any:
    return {name: value for name, value in event.items() if name in _FIELDS}


def page_fault_event(fault: Mapping[str, Any], *, environment: str) -> dict[str, Any]:
    """The Sentry event of one page fault, from its body alone. Sentry too wants the outermost
    frame first."""
    frames = [{"filename": frame["file"], "lineno": frame["line"], "colno": frame["column"],
               "in_app": True} for frame in fault["frames"]]
    thrown: dict[str, Any] = {"type": fault["kind"]}
    if frames:
        thrown["stacktrace"] = {"frames": frames}
    return {
        "platform": "javascript", "level": "error",
        "environment": environment or "unknown", "release": fault["release"],
        "exception": {"values": [thrown]},
        "tags": {name: str(fault[name]).lower() if name == "online" else str(fault[name])
                 for name in _TAGS if fault[name] not in (None, "")},
        # Sentry gives a JavaScript event the address it came from, here Nora's own, unless told.
        "sdk": {"name": "nora.page_faults", "version": "1", "settings": {"infer_ip": "never"}},
    }


class PageFaultSender:
    """Hands page faults to Sentry from a thread of its own. Made by `open_page_faults`."""

    def __init__(self, client: Client, environment: str) -> None:
        self._client, self._environment = client, environment

    def send(self, fault: Mapping[str, Any]) -> None:
        """Put one in the queue, or drop it when the queue is full. It never waits for Sentry."""
        event: Any = page_fault_event(fault, environment=self._environment)
        self._client.capture_event(event)

    async def aclose(self) -> None:
        """Give what waits `CLOSE_SECONDS`, then drop it."""
        await asyncio.to_thread(self._client.close, timeout=CLOSE_SECONDS)


def open_page_faults(
    *, enabled: bool, errors_enabled: bool, dsn: str, environment: str = "",
) -> PageFaultSender | None:
    """A sender while both switches are on and Sentry can be addressed, else None with the reason
    logged. It costs crash reports at most, never the process."""
    if not enabled:
        return None
    if not errors_enabled or not dsn:
        log.warning("page faults are not passed on: %s", "[obs.errors] enabled is false"
                    if not errors_enabled else "the variable [obs.errors] dsn_env names is unset")
        return None
    try:
        from sentry_sdk.client import Client
    except ImportError:
        log.warning("page faults are not passed on: sentry_sdk is not installed")
        return None
    try:
        client = Client(
            dsn=dsn, default_integrations=False, auto_enabling_integrations=False,
            send_default_pii=False, server_name="", before_send=_only_ours,
            transport_queue_size=WAITING, send_client_reports=False,
            auto_session_tracking=False, enable_backpressure_handling=False,
            enable_metrics=False, spotlight=False,
        )
    except Exception as exc:  # noqa: BLE001 — its own words may hold the address
        log.warning("page faults are not passed on: Sentry's client refused its settings (%s)",
                    type(exc).__name__)
        return None
    log.info("page faults are passed on to Sentry")
    return PageFaultSender(client, environment)
