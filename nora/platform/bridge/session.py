"""One-hot upstream session state for the Python bridges."""

from typing import Literal, get_args

from opentelemetry.metrics import get_meter

SessionState = Literal["connected", "disconnected", "logged_out", "unavailable"]
_STATES = get_args(SessionState)

_meter = get_meter(__name__)
_STATE = _meter.create_gauge("nora.bridge.session.state")
_DISCONNECTS = _meter.create_counter("nora.bridge.session.disconnects")


class BridgeSession:
    """Publish the observed session state and count genuine disconnect edges."""

    def __init__(self, platform: str) -> None:
        self._platform = platform
        self._state: SessionState | None = None

    def observe(self, state: SessionState, *, reason: str = "unknown") -> None:
        if self._state == state:
            return
        if self._state == "connected" and state in ("disconnected", "logged_out"):
            _DISCONNECTS.add(1, {"nora.platform": self._platform, "reason": reason})
        self._state = state
        for candidate in _STATES:
            _STATE.set(
                int(candidate == state), {"nora.platform": self._platform, "state": candidate}
            )
