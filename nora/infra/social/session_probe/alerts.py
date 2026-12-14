"""Record alerts durably even when delivery fails. False reports a failed delivery without
losing the probe result.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger("nora.session_probe")


@dataclass(frozen=True)
class AlertMessage:
    network: str  # instagram | x | linkedin | probe
    reason: str
    summary: str


class AlertSink(Protocol):
    def send(self, message: AlertMessage) -> bool: ...


class LogSink:
    """Always-on floor: a JSON log line the journal keeps."""

    def send(self, message: AlertMessage) -> bool:
        log.warning(
            json.dumps({"alert": message.reason, "network": message.network,
                        "summary": message.summary})
        )
        return True


class FanOutSink:
    def __init__(self, sinks: list[AlertSink]) -> None:
        self._sinks = sinks

    def send(self, message: AlertMessage) -> bool:
        results = [s.send(message) for s in self._sinks]
        return all(results)
