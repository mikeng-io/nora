"""Live calls in a release: the installed wrapper runs the call host, from Nora's own image, only
beside the public door while `[live_call]` is enabled, and hands each side its own credentials."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import tomli_w
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from nora.web.v1.services import issue_service_credential
from scripts import secret_delivery
from tests.unit.test_installed_ory import DOCKER_CLI
from tests.unit.test_portal_in_release import ON, ROOT, Host
from tests.unit.test_portal_in_release import host as host

CALLS = ON.replace("[api.public]", '[api]\nprivate_host = "0.0.0.0"\n[api.public]') + """
[api.services.call-host]
contracts = ["voice"]
collections = ["voice.live-passes"]
recogniser_env = "NORA_SERVICE_CALL_HOST"
[google_cloud]
location = "global"
[live_call]
enabled = true
people = ["ada"]
"""
GOOGLE = "GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"
READ = {"public-door": {"CALL_HOST_DOOR_CREDENTIAL"},
        "call-host": {"CALL_HOST_DOOR_RECOGNISER", "CALL_HOST_CREDENTIAL", GOOGLE}}


@pytest.fixture(scope="module")
def credentials() -> dict[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption()).decode("ascii")
    door, door_recogniser = issue_service_credential()
    own, own_recogniser = issue_service_credential()
    return {
        "CALL_HOST_DOOR_CREDENTIAL": door, "CALL_HOST_DOOR_RECOGNISER": door_recogniser,
        "CALL_HOST_CREDENTIAL": own, "NORA_SERVICE_CALL_HOST": own_recogniser,
        GOOGLE: json.dumps({
            "type": "service_account", "project_id": "generated", "private_key": key,
            "client_email": "nora@example.org",
            "token_uri": "https://oauth2.googleapis.com/token"}, indent=1)}


@pytest.fixture
def calls(host: Host, credentials: dict[str, str]) -> Host:
    host.credentials |= credentials
    return host


def _added(host: Host, config: str) -> tuple[dict[str, Any], dict[str, Any]]:
    host.configure(config.replace("[live_call]\nenabled = true", "[live_call]\nenabled = false"))
    without = host.deploy()["services"]
    host.configure(config)
    return host.deploy()["services"], without


@DOCKER_CLI
def test_switched_on_it_adds_the_call_host_and_gives_each_side_its_own_credentials(
    calls: Host, credentials: dict[str, str],
) -> None:
    services, without = _added(calls, CALLS)
    call_host = services.pop("call-host")
    assert call_host["image"] == calls.manifest["services"]["nora"]
    assert "ports" not in call_host and set(call_host["networks"]) == {"nora"}
    [mount] = call_host["volumes"]
    assert (mount["target"], mount.get("read_only")) == ("/app/config.toml", True)
    assert set(call_host["environment"]) == READ["call-host"] | {"TZ"}
    assert "\n" not in call_host["environment"][GOOGLE]
    assert (services["public-door"]["environment"].pop("CALL_HOST_DOOR_CREDENTIAL")
            == credentials["CALL_HOST_DOOR_CREDENTIAL"])
    # Nothing else of the installation moved, and Nora holds none of the call's credentials.
    assert services == without
    held = services["nora"]["environment"]
    assert held["NORA_SERVICE_CALL_HOST"] == credentials["NORA_SERVICE_CALL_HOST"]
    assert not {name for name in held if name.startswith("CALL_HOST_")}
    for stage in ("pull", "recreate"):
        [command] = calls.stage(stage)
        assert "call-host" in command


@DOCKER_CLI
def test_the_candidate_is_checked_with_what_the_call_host_is_given(
    calls: Host, monkeypatch: pytest.MonkeyPatch, example_config_path: Path,
) -> None:
    """Over a whole configuration, and without the files of people that the container has not."""
    config = tomllib.loads(example_config_path.read_text()) | tomllib.loads(CALLS)
    config["platforms"]["signal"]["mode"] = "direct"
    config["identity"]["managed"] = {
        "kratos_admin_url": "http://kratos:4434", "kratos_public_url": "http://kratos:4433"}
    given: dict[str, str] = {}
    run = calls.run

    def checked(command: list[str], *, stage: str, output: bool = False) -> str:
        if stage == "call-host-validation":
            env = dict(line.split("=", 1) for line in
                       Path(command[command.index("--env-file") + 1]).read_text().splitlines())
            mounted = command[command.index("-v") + 1].split(":", 1)[0]
            check = command[-1].replace("/tmp/config.toml", mounted)  # noqa: S108
            done = subprocess.run(  # noqa: S603
                [sys.executable, "-c", check], cwd=ROOT, check=False, capture_output=True,
                text=True, env={**env, "PYTHONPATH": str(ROOT)})
            assert done.returncode == 0, done.stderr[-2000:]
            given.update(env)
        return run(command, stage=stage, output=output)

    monkeypatch.setattr(calls.wrapper, "run", checked)
    calls.configure(tomli_w.dumps(config))
    calls.deploy()
    assert set(given) == READ["call-host"] | {"TZ"}


@DOCKER_CLI
@pytest.mark.parametrize("missing", sorted(READ["public-door"] | READ["call-host"]))
def test_a_missing_credential_refuses_the_release_before_anything_changes(
    calls: Host, missing: str, capsys: pytest.CaptureFixture[str],
) -> None:
    del calls.credentials[missing]
    calls.configure(CALLS)
    with pytest.raises(ValueError, match="lack a credential"):
        calls.deploy()
    assert missing in capsys.readouterr().out
    assert not calls.stage("pull") and not calls.stage("recreate")


@DOCKER_CLI
@pytest.mark.parametrize("how", ["switched off", "without the door", "an older release"])
def test_without_calls_the_call_host_is_removed(
        calls: Host, how: str, capsys: pytest.CaptureFixture[str]) -> None:
    calls.answers = {"live-call-find-containers": "generated-container"}
    config = CALLS
    if how == "switched off":
        config = CALLS.replace("[live_call]\nenabled = true", "[live_call]\nenabled = false")
    elif how == "without the door":
        config = CALLS.replace("[api.public]\nenabled = true", "[api.public]\nenabled = false")
    else:
        del calls.tree["x-nora-live-call"]
    calls.configure(config)
    assert "call-host" not in calls.deploy()["services"]
    assert calls.stage("live-call-remove-containers") == [
        ["docker", "rm", "-f", "generated-container"]]
    assert ("carries no call host" in capsys.readouterr().out) is (how == "an older release")


def test_names_that_config_gives_are_followed_and_a_loose_switch_is_refused() -> None:
    settings = {"live_call": {"enabled": True, "credential_env": "RENAMED"}}
    read = secret_delivery.live_call_credentials(settings, {"RENAMED": "own"})
    assert read["call-host"]["RENAMED"] == "own"
    assert "RENAMED" not in secret_delivery.service_references(settings)["nora"]
    with pytest.raises(ValueError, match="boolean"):
        secret_delivery.live_call_settings({"live_call": {"enabled": "true"}})


def test_qwen_provider_delivers_only_the_qwen_key_to_the_call_host() -> None:
    settings = {"live_call": {"enabled": True, "provider": "qwen"}}
    read = secret_delivery.live_call_credentials(
        settings, {"QWEN_CLOUD_API_KEY": "generated-qwen-key", GOOGLE: "should-not-leak"})
    assert set(read["call-host"]) == {
        "CALL_HOST_DOOR_RECOGNISER", "CALL_HOST_CREDENTIAL", "QWEN_CLOUD_API_KEY"}
    assert read["call-host"]["QWEN_CLOUD_API_KEY"] == "generated-qwen-key"
    assert GOOGLE not in read["call-host"]
    nora_refs = secret_delivery.service_references(settings)["nora"]
    assert "QWEN_CLOUD_API_KEY" not in nora_refs
    assert GOOGLE not in nora_refs

    renamed = {"live_call": {"enabled": True, "provider": "qwen", "api_key_env": "CUSTOM_QWEN"}}
    assert secret_delivery.live_call_credentials(
        renamed, {"CUSTOM_QWEN": "k"})["call-host"]["CUSTOM_QWEN"] == "k"
