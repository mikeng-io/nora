"""The counters of live calls (docs/design/voice/live-call.md): never a person or a word in one."""

from __future__ import annotations

#: name, help text, label names.
LIVE_CALL_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "nora_live_calls_total",
        "Live calls by outcome: opened, denied, unavailable (never opened), ended (somebody "
        "ended it or a limit did), cut_off (its host went silent or its hold was lost), "
        "cancelled (Nora stopped).",
        ("outcome",),
    ),
    (
        "nora_live_looks_total",
        "Tool calls made for a live call, by outcome (found/nothing/unavailable).",
        ("outcome",),
    ),
    (
        "nora_live_speech_stopped_total",
        "Lines of a live call that were stopped because their words may not be said.",
        ("reason",),
    ),
)
