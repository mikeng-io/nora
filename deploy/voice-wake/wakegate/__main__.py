"""Entry point: config.toml and environment to `Config` to `WakeService`.

config.toml owns the model's knobs, read once, and no variable overrides one. The environment owns
the bind addresses, Nora's address and the two secrets. No server is named in either.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from .config_toml import DEFAULT_PATH, load_sections
from .log_line import write_log_lines
from .service import CREDENTIAL_ENV, Config, WakeService

log = logging.getLogger(__name__)


def build_config(config_path: Path = DEFAULT_PATH, env: dict[str, str] | None = None) -> Config:
    e = os.environ if env is None else env
    wake, stt, voice = load_sections(config_path)
    # No deployment identity is read here. The guild and the channel arrive per
    # CONNECTION in the sidecar's hello frame, so one gate serves every guild and nothing
    # per-guild is configured.
    d = Config()  # code defaults; config.toml keys override them
    return Config(
        listen_host=e.get("WAKE_LISTEN_HOST", d.listen_host),
        listen_port=int(e.get("WAKE_LISTEN_PORT", d.listen_port)),
        health_host=e.get("WAKE_HEALTH_HOST", d.health_host),
        health_port=int(e.get("WAKE_HEALTH_PORT", d.health_port)),
        model_path=str(wake.get("model_path", d.model_path)),
        threshold=float(wake.get("threshold", d.threshold)),
        silence_tail_ms=int(wake.get("silence_tail_ms", d.silence_tail_ms)),
        max_utterance_s=float(wake.get("max_utterance_s", d.max_utterance_s)),
        silence_rms=float(wake.get("silence_rms", d.silence_rms)),
        vad_enabled=bool(wake.get("vad_enabled", d.vad_enabled)),
        vad_threshold=float(wake.get("vad_threshold", d.vad_threshold)),
        stt_url=str(stt.get("endpoint", d.stt_url)),
        stt_model=str(wake.get("stt_model", d.stt_model)),
        stt_language=str(stt.get("language", d.stt_language)),
        stt_timeout_s=float(stt.get("timeout_seconds", d.stt_timeout_s)),
        voice=voice,
        nora_url=e.get("NORA_INTAKE_URL", d.nora_url),
        nora_credential=e.get(CREDENTIAL_ENV, "").strip(),
        bridge_token=e.get("NORA_BRIDGE_TOKEN", ""),
    )


def main() -> None:
    write_log_lines("voice-wake")
    cfg = build_config()
    log.info(
        "effective config: model=%s threshold=%.2f stt=%s/%s lang=%s end-of-speech=%s "
        "silence_tail_ms=%d max_utterance_s=%.1f silence_rms=%.0f",
        cfg.model_path, cfg.threshold, cfg.stt_url, cfg.stt_model, cfg.stt_language,
        f"vad@{cfg.vad_threshold:.2f}" if cfg.vad_enabled else "rms",
        cfg.silence_tail_ms, cfg.max_utterance_s, cfg.silence_rms,
    )
    asyncio.run(WakeService(cfg).run())


if __name__ == "__main__":
    main()
