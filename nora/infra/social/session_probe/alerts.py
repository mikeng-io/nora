"""Record alerts durably even when delivery fails. False reports a failed delivery without
losing the probe result.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger("nora.session_probe")


@dataclass(frozen=True)
class AlertMessage:
    network: str  # instagram | x | linkedin | probe
    reason: str
    summary: str
    ended: bool = False


class AlertSink(Protocol):
    def send(self, message: AlertMessage) -> bool: ...


class LogSink:
    """Always-on floor: a log line the journal keeps. The alert rule stays on from a line with
    `alert` to the one with the same `network` and reason in `alert_ended`."""

    def send(self, message: AlertMessage) -> bool:
        key = "alert_ended" if message.ended else "alert"
        log.warning(message.summary, extra={key: message.reason, "network": message.network})
        return True


class FanOutSink:
    def __init__(self, sinks: list[AlertSink]) -> None:
        self._sinks = sinks

    def send(self, message: AlertMessage) -> bool:
        results = [s.send(message) for s in self._sinks]
        return all(results)
