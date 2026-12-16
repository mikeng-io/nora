"""Diagnostics for bounded graph reads."""

import logging
from time import monotonic

log = logging.getLogger("nora.memory.query")


def statement_failure(phase: str, exc: Exception, started: float, *, expired: bool = False) -> str:
    sqlstate = getattr(getattr(exc, "orig", exc), "sqlstate", None)
    cause = (
        "statement_timeout"
        if expired or isinstance(exc, TimeoutError) or sqlstate == "57014"
        else "statement_failed"
    )
    log.warning(
        "graph read phase=%s cause=%s sqlstate=%s duration_ms=%.0f",
        phase, cause, sqlstate or "-", (monotonic() - started) * 1000,
    )
    return cause
