"""A credential is good at one bridge only: each bridge is given what recognises its own callers,
under settings of its own that the secret delivery knows."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from scripts.secret_delivery import (
    NATIVE_CREDENTIALS,
    projection,
    validate_bridge_credentials,
    validate_voice_credentials,
)

ROOT = Path(__file__).resolve().parents[2]
_SERVICES = {
    **yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"],
    "telegram-bridge": yaml.safe_load(
        (ROOT / "deploy/telegram-bridge/compose.yaml").read_text())["services"]["telegram-bridge"]}


@pytest.mark.parametrize("platform", ["signal", "discord", "telegram"])
@pytest.mark.parametrize("caller", ["", "PROJECTION_", "OPERATOR_"])
def test_a_bridge_recognises_each_caller_by_a_setting_of_its_own(platform, caller):
    settings = dict(line.split("=", 1)
                    for line in _SERVICES[f"{platform}-bridge"]["environment"])
    own = f"{platform.upper()}_BRIDGE_{caller}RECOGNISER"
    assert settings[f"NORA_BRIDGE_{caller}RECOGNISER"] == f"${{{own}:-}}"
    assert own in NATIVE_CREDENTIALS


@pytest.mark.parametrize(("mode", "named", "asks"), [
    ("bridge", {}, False), ("bridge", {"controller_credential_env": "ITS_NAME"}, False),
    ("direct", {}, True), ("direct", {"controller_credential_env": "ITS_NAME"}, True)])
def test_nora_has_the_audio_controllers_credential_only_where_she_asks_them(mode, named, asks):
    name = named.get("controller_credential_env", "VOICE_CONTROLLER_CREDENTIAL")
    config = {"platforms": {"discord": {"enabled": True, "mode": mode}}, "speech": {"tts": {
        "sidecars": [{"guild": "1", "endpoint": "http://voice-sidecar:4600"}], **named}}}

    given = projection(config, {name: "made-up"})["services"]

    assert (name in given["nora"]["environment"]) is asks
    assert not any(one.startswith("VOICE_") for one in _SERVICES["nora"]["environment"])
    assert "VOICE_CONTROLLER_CREDENTIAL=${VOICE_CONTROLLER_CREDENTIAL:-}" in (
        _SERVICES["discord-bridge"]["environment"])
    assert not named or given["discord-bridge"]["environment"] == {name: "made-up"}


def test_nora_starts_after_every_bridge_and_none_can_hold_her_back():
    telegram = yaml.safe_load((ROOT / "deploy/telegram-bridge/compose.yaml").read_text())
    waits = _SERVICES["nora"]["depends_on"] | telegram["services"]["nora"]["depends_on"]
    bridges = {name for name in _SERVICES if name.endswith("-bridge")}
    assert bridges == {f"{p}-bridge" for p in (
        "signal", "discord", "whatsapp", "instagram", "telegram")}
    for bridge in bridges:
        assert waits[bridge]["condition"] == "service_healthy"
        assert waits[bridge].get("required", True) is False  # no platform needs another


@pytest.mark.parametrize("platform", ["WHATSAPP", "INSTAGRAM"])
def test_the_operator_setting_of_every_other_bridge_is_a_credential_too(platform):
    assert f"{platform}_BRIDGE_OPERATOR_RECOGNISER" in NATIVE_CREDENTIALS


_PAIRS = {f"{platform}_BRIDGE_{caller}{half}"
          for platform in ("SIGNAL", "DISCORD", "WHATSAPP", "INSTAGRAM")
          for caller in ("", "PROJECTION_", "INTAKE_") for half in ("CREDENTIAL", "RECOGNISER")}


def _resolved(told: set[str]) -> dict:
    """The services as Compose resolves them where only these settings are there."""
    return {"services": {name: {"environment": {
        key: re.sub(
            r"\$\{(\w+)(?::-([^}]*))?[^}]*\}",
            lambda m: "x" if m[1] in told else (m[2] or ""),
            value,
        )
        for key, _, value in (line.partition("=") for line in _SERVICES[name]["environment"])}}
        for name in ("nora", "bridge-projection", "signal-bridge", "discord-bridge",
                     "whatsapp-bridge", "instagram-bridge", "voice-sidecar", "voice-wake")}}


@pytest.mark.parametrize("lacking", sorted(_PAIRS))
def test_the_wrapper_names_what_a_bridge_in_use_lacks(lacking, capsys):
    settings = {
        "api": {"private_host": "0.0.0.0"},
        "platforms": {"signal": {"account": "", "mode": "bridge"}, **{
            name: {"enabled": True, "mode": "bridge"} for name in ("discord", "whatsapp")},
            "instagram": {"enabled": True}},
    }
    validate_bridge_credentials(_resolved(_PAIRS), settings)
    with pytest.raises(ValueError, match="lacks a credential"):
        validate_bridge_credentials(_resolved(_PAIRS - {lacking}), settings)
    assert capsys.readouterr().out == (
        f"BRIDGES: not set, so nothing was replaced: {lacking}\n")


def test_the_wrapper_refuses_loopback_private_host_when_container_bridges_hand_over(capsys):
    signal = {name for name in _PAIRS if name.startswith("SIGNAL")}
    settings = {"platforms": {"signal": {"mode": "bridge"}}}
    with pytest.raises(ValueError, match="lacks a credential"):
        validate_bridge_credentials(_resolved(signal), settings)
    assert '[api] private_host = "0.0.0.0"' in capsys.readouterr().out


def test_the_wrapper_asks_nothing_for_a_bridge_not_in_use_or_of_an_older_release():
    signal = {name for name in _PAIRS if name.startswith("SIGNAL")}
    off = {"api": {"private_host": "0.0.0.0"},
           "platforms": {"signal": {"mode": "bridge"}, "discord": {"enabled": False}}}
    validate_bridge_credentials(_resolved(signal), off)
    older = {"services": {"signal-bridge": {"environment": {"NORA_BRIDGE_API_TOKEN": "x"}}}}
    validate_bridge_credentials(older, off)


def test_the_wrapper_asks_nothing_for_a_bridge_where_nora_holds_the_connection_herself():
    validate_bridge_credentials(_resolved(set()), {"platforms": {
        "signal": {"mode": "direct"}, "discord": {"enabled": True, "mode": "direct"}}})


def test_the_wrapper_asks_for_the_credential_the_settings_name(capsys):
    signal = {name for name in _PAIRS if name.startswith("SIGNAL")}
    settings = {
        "api": {"private_host": "0.0.0.0"},
        "platforms": {"signal": {"mode": "bridge", "credential_env": "ITS_NAME"}},
    }
    with pytest.raises(ValueError, match="lacks a credential"):
        validate_bridge_credentials(_resolved(signal), settings)
    assert "replaced: ITS_NAME\n" in capsys.readouterr().out
    model = _resolved(signal - {"SIGNAL_BRIDGE_CREDENTIAL"})
    given = projection(settings, {"ITS_NAME": "made-up"})["services"]["nora"]["environment"]
    model["services"]["nora"]["environment"].update(given)
    validate_bridge_credentials(model, settings)


_VOICE = {"VOICE_CONTROLLER_CREDENTIAL", "VOICE_CONTROLLER_RECOGNISER", "VOICE_OWNER_CREDENTIAL",
          "VOICE_WAKE_CREDENTIAL", "WAKE_RECOGNISER"}


def _with_a_voice(mode: str, told: set[str]) -> tuple[dict, dict]:
    """The settings of a server with a voice, and the services with what the delivery adds."""
    services = {"voice-wake": {"kinds": ["intake.woken_utterance"],
                               "recogniser_env": "WAKE_RECOGNISER"}}
    if mode == "direct":
        services["voice-sidecar"] = {"kinds": ["voice.playback_event"],
                                     "recogniser_env": "OWNER_RECOGNISER"}
    settings = {"platforms": {"discord": {"enabled": True, "mode": mode}},
                "speech": {"tts": {"sidecars": [{"guild": "1"}]}}, "api": {"services": services}}
    model = _resolved(told)
    given = projection(settings, dict.fromkeys(told, "x"))["services"]["nora"]["environment"]
    model["services"]["nora"]["environment"].update(given)
    return model, settings


@pytest.mark.parametrize(("mode", "lacking"), [
    (mode, name) for mode, owner in (("bridge", "VOICE_OWNER_RECOGNISER"),
                                     ("direct", "OWNER_RECOGNISER"))
    for name in sorted(_VOICE | {owner})])
def test_the_wrapper_names_what_a_voice_in_use_lacks(mode, lacking, capsys):
    whole = _VOICE | {"VOICE_OWNER_RECOGNISER" if mode == "bridge" else "OWNER_RECOGNISER"}
    validate_voice_credentials(*_with_a_voice(mode, whole))
    with pytest.raises(ValueError, match="lacks a credential"):
        validate_voice_credentials(*_with_a_voice(mode, whole - {lacking}))
    assert capsys.readouterr().out == f"VOICE: not set, so nothing was replaced: {lacking}\n"


def test_the_wrapper_names_a_wake_gate_nora_does_not_know(capsys):
    model, settings = _with_a_voice("bridge", _VOICE | {"VOICE_OWNER_RECOGNISER"})
    del settings["api"]
    with pytest.raises(ValueError, match="lacks a credential"):
        validate_voice_credentials(model, settings)
    assert "an entry in [api.services] with intake.woken_utterance" in capsys.readouterr().out


def test_the_wrapper_asks_nothing_without_a_voice_or_of_an_older_release():
    model, settings = _with_a_voice("bridge", set())
    validate_voice_credentials(model, settings | {"speech": {"tts": {"sidecars": []}}})
    del model["services"]["voice-sidecar"]["environment"]["VOICE_CONTROLLER_RECOGNISER"]
    validate_voice_credentials(model, settings)
