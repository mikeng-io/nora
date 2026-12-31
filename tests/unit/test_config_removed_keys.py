"""A host's config.toml may still hold keys that left the schema: it starts, and they are named."""

import logging
import tomllib

import pytest

from nora.config import REMOVED_KEYS, ConfigError, load
from nora.subject import UNRESOLVED, config_default
from nora.subject.config_schema import validate_config

#: The lines an old file holds, by table. Each value is a marker that must never reach the log.
_OLD_LINES = {
    "": ["record_query"],
    "assess": ["nightly_at", "rollup_diff_window_seconds", "store_timeout_seconds", "timezone"],
    "cognition": [
        "floor_grace_seconds", "max_consecutive_failures", "max_items", "max_self_wakes",
        "max_self_wakes_per_day", "message_chars", "model_window_tokens",
        "overflow_window_fraction", "own_send_lookback_seconds", "own_sends_max",
        "register_lines", "reply_quiet_seconds", "rollup_delay_seconds", "time_floors",
        "upcoming_days",
    ],
    "computer.browse": ["temperature"],
    "doctrine": ["display_name"],
    "dreamer": ["max_unit_hold_seconds", "store_timeout_seconds"],
    "identity.authentication": ["portal"],
    "identity.managed": ["keto_key_env", "keto_read_url", "keto_write_url"],
    "image_gen.openai_codex": ["responses_model"],
    "lessons": [
        "batch_limit", "correction_quiet_seconds", "horizon_seconds", "stale_seconds"],
    "media": [
        "sticker_description_max_chars", "sticker_prompt_max_tokens", "sticker_timeout_seconds"],
    "media.describe.audio": ["chunk_max", "chunk_seconds"],
    "media.describe.image": ["chunk_max", "chunk_seconds"],
    "music": ["crossfade_seconds"],
    "otp": ["api_token_env"],
    "social.instagram.summons": ["poll_seconds"],
    "speech.tts": ["duck_gain", "duck_ramp_ms"],
    "speech.wake": ["enabled"],
    "standing": ["max_slot_hold_seconds", "reasoning_effort", "timeout_seconds"],
}
_MARKER = "private-marker"


def _old_file(text: str) -> str:
    for table, keys in _OLD_LINES.items():
        lines = "".join(f'{key} = "{_MARKER}"\n' for key in keys)
        header = f"\n[{table}]\n"
        if not table:
            text = lines + text
        elif header in text:
            text = text.replace(header, header + lines, 1)
        else:
            text += header + lines
    return text


@pytest.fixture
def config_path(example_config_path, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    return example_config_path


def test_an_old_file_holding_every_removed_key_starts_and_names_them_once(config_path, caplog):
    config_path.write_text(_old_file(config_path.read_text()))
    with caplog.at_level(logging.WARNING, logger="nora.config"):
        load(config_path)
    (record,) = [r for r in caplog.records if r.name == "nora.config"]
    named = record.getMessage().partition("ignored: ")[2].split(", ")
    assert named == list(REMOVED_KEYS)
    assert _MARKER not in record.getMessage()


def test_the_example_file_holds_no_removed_key(config_path, caplog):
    with caplog.at_level(logging.WARNING, logger="nora.config"):
        load(config_path)
    assert not [r for r in caplog.records if r.name == "nora.config"]


def test_an_unknown_key_beside_a_removed_one_is_still_refused(config_path):
    text = config_path.read_text().replace(
        "\n[standing]\n", "\n[standing]\ntimeout_seconds = 2\ntimeout_second = 2\n", 1)
    config_path.write_text(text)
    with pytest.raises(ConfigError, match=r"standing\.timeout_second\b"):
        load(config_path)


def test_no_removed_key_is_still_a_setting():
    """A field under a removed name would be dropped unread from every file."""
    assert [key for key in REMOVED_KEYS if config_default(key) is not UNRESOLVED] == []


def test_the_eval_schema_check_takes_an_old_file_and_leaves_it_alone(config_path):
    tree = tomllib.loads(_old_file(config_path.read_text()))
    validate_config(tree, base=config_path.parent)
    assert tree["standing"]["timeout_seconds"] == _MARKER
