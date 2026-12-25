"""Read the wake gate's knobs from Nora's config.toml: `[speech.wake]`, the shared
`[speech.stt]` and whether `[speech.tts]` gives any server a voice. Without the file or a section
the defaults of `service.Config` stand. This container does not import nora.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULT_PATH = Path("/app/config.toml")


def load_sections(
    path: Path = DEFAULT_PATH,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """`[speech.wake]` and `[speech.stt]`, empty when absent, and whether any server has a voice.
    Raises on a malformed file, which defaults must not silently replace."""
    if not path.is_file():
        log.warning("config.toml not found at %s — using built-in defaults", path)
        return {}, {}, False
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    speech = data.get("speech", {}) or {}
    wake = dict(speech.get("wake", {}) or {})
    stt = dict(speech.get("stt", {}) or {})
    log.info("config.toml loaded from %s: [speech.wake] keys=%s, [speech.stt] keys=%s",
             path, sorted(wake), sorted(stt))
    return wake, stt, bool((speech.get("tts", {}) or {}).get("sidecars"))
