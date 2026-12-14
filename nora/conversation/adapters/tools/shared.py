from __future__ import annotations


def platform_message_id_of(raw: object) -> str | None:
    """Read id on Discord and WhatsApp, message_id on Instagram, where a missing key silently
    unthreads replies. Return None on malformed events rather than risk quoting the wrong
    message. Keep platform differences independently testable."""
    if not isinstance(raw, dict):
        return None
    for key in ("id", "message_id"):
        value = raw.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            text = str(value)
            if text:
                return text
    return None
