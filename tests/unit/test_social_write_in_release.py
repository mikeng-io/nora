"""The social write bridge in a release: the installed wrapper runs it, from Nora's own image, only
while `[social.actions]` is enabled, and an installation with it off is what it was before."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import komodo_deploy, release_bundle
from tests.unit.test_installed_ory import DOCKER_CLI, today_env

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "social-write-release"
OFF, ON = "[social.actions]\nenabled = false\n", "[social.actions]\nenabled = true\n"
CREDENTIALS = {
    "NORA_SOCIAL_WRITE_TOKEN": "generated-write", "NORA_SOCIAL_ACTION_SECRET": "generated$sign",
    "NORA_SOCIAL_RECOVERY_TOKEN": "generated-recovery",
    "NORA_INSTAGRAM_WRITE_TOKEN": "generated-instagram",
}


class Host:
    """A host with the wrapper installed: Compose reads the files for real, the bridge's own check
    runs for real, and every command that would change something is only recorded."""

    def __init__(self, directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.runtime, self.control = directory / "runtime", directory / "control"
        self.runtime.mkdir()
        self.control.mkdir()
        source = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
        images = {name: f"{release_bundle.REGISTRY}{name}@sha256:" + "a" * 64
                  for name in release_bundle.BUILDS}
        self.tree, self.manifest = release_bundle.render(source, images, "v8.1.0", "b" * 40)
        self.calls: list[tuple[str, list[str]]] = []
        self.models: list[dict[str, Any]] = []
        self.running: list[str] = []
        self._run = komodo_deploy.run
        shutil.copy(ROOT / "scripts/verify-deploy.py", self.control)
        monkeypatch.setattr(komodo_deploy, "__file__", str(self.control / "komodo_deploy.py"))
        monkeypatch.setattr(komodo_deploy, "run", self.run)
        monkeypatch.setattr(time, "sleep", lambda _seconds: None)
        self.credentials = {
            **today_env((ROOT / "docker-compose.yml").read_text(), self.runtime), **CREDENTIALS}

    def deploy(self, config: str) -> dict[str, Any]:
        """Apply the release and answer the Compose model its services were started from."""
        (self.runtime / "config.toml").write_text(config)
        (self.runtime / "secret.toml").write_text("[credentials]\n" + "".join(
            f"{name} = {json.dumps(value)}\n" for name, value in self.credentials.items()))
        path = self.control / "compose.json"
        path.write_text(json.dumps(self.tree))
        self.calls.clear()
        self.models.clear()
        komodo_deploy.apply_release(["docker", "compose", "-p", PROJECT, "-f", str(path)],
                                    self.manifest, self.runtime, PROJECT)
        return self.models[-1]

    def stage(self, name: str) -> list[list[str]]:
        return [command for stage, command in self.calls if stage == name]

    def run(self, command: list[str], *, stage: str, output: bool = False) -> str:
        self.calls.append((stage, command))
        if "config" in command and command[:2] == ["docker", "compose"]:
            text = self._run(command, stage=stage, output=True)
            if stage == "final-compose-config":
                self.models.append(json.loads(text))
            return text
        if stage in ("social-write-validation", "accounts-validation"):
            env = dict(line.split("=", 1) for line in
                       Path(command[command.index("--env-file") + 1]).read_text().splitlines())
            subprocess.run([sys.executable, "-c", command[-1]], cwd=ROOT, check=True,  # noqa: S603
                           capture_output=True, env={**env, "PYTHONPATH": str(ROOT)})
        if stage in ("social-write-find-containers", "accounts-find-containers"):
            return "\n".join(self.running)
        if stage == "stamp-readback":
            return json.dumps(self.manifest)
        return self._read_back(command) if stage == "readback" else ""

    def _read_back(self, command: list[str]) -> str:
        if command[1] == "image":
            return command[3]
        started = [word for command in self.stage("recreate") for word in command]
        if command[1] == "ps":
            return "\n".join(name for name in self.models[-1]["services"] if name in started)
        return json.dumps([{
            "Id": name, "Image": self.models[-1]["services"][name]["image"], "RestartCount": 0,
            "State": {"Running": True}, "Config": {"Labels": {
                "com.docker.compose.project": PROJECT, "com.docker.compose.service": name}},
        } for name in command[3:]])


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    return Host(tmp_path, monkeypatch)


@DOCKER_CLI
def test_switched_off_a_deployment_is_what_it_was_without_the_bridge(host: Host) -> None:
    with_bridge, calls = host.deploy(OFF), list(host.calls)
    del host.tree["x-nora-social-write"]
    without = host.deploy(OFF)
    assert with_bridge.pop("x-nora-social-write")
    assert with_bridge == without

    def changed(commands: list[tuple[str, list[str]]]) -> list[list[str]]:
        return [command for stage, command in commands if stage in ("pull", "recreate")]

    assert changed(calls) == changed(host.calls) != []
    assert not any("social-write" in command for _, command in calls)


@DOCKER_CLI
def test_switched_on_it_adds_the_bridge_and_gives_instagram_its_bearer(host: Host) -> None:
    without = host.deploy(OFF)
    model = host.deploy(ON)
    service = model["services"].pop("social-write")
    assert service["image"] == host.manifest["services"]["nora"]
    assert "ports" not in service and set(service["networks"]) == {"nora"}
    [state] = service["volumes"]
    assert (state["type"], state["target"]) == ("volume", "/app/data")
    assert service["environment"]["NORA_SOCIAL_WRITE_STATE_DIR"] == state["target"]
    given = {k: v.replace("$$", "$") for k, v in service["environment"].items() if k in CREDENTIALS}
    assert given == CREDENTIALS
    for stage in ("pull", "recreate"):
        [command] = host.stage(stage)
        assert "social-write" in command
    # The rest of the installation is unchanged but for the one bearer of the Instagram bridge.
    instagram = model["services"]["instagram-bridge"]["environment"]
    assert instagram.pop("NORA_INSTAGRAM_WRITE_TOKEN") == "generated-instagram"
    assert model["services"] == without["services"]
    held = json.dumps(model["services"]["nora"]["environment"])
    assert "generated-recovery" not in held and "generated-instagram" not in held


@DOCKER_CLI
def test_the_bridge_follows_the_names_config_gives_the_shared_values(host: Host) -> None:
    host.credentials["GENERATED_WRITE"] = "renamed"
    model = host.deploy(ON + 'auth_token_env = "GENERATED_WRITE"\n')
    given = model["services"]["social-write"]["environment"]
    assert {"NORA_SOCIAL_WRITE_TOKEN": "renamed"}.items() <= given.items()
    with pytest.raises(ValueError, match="auth_token_env"):
        host.deploy(ON + 'auth_token_env = "A}B"\n')


@DOCKER_CLI
def test_switching_it_off_removes_the_container_and_keeps_its_halt(host: Host) -> None:
    host.running = ["generated-container"]
    model = host.deploy(OFF)
    assert host.stage("social-write-remove-containers") == [
        ["docker", "rm", "-f", "generated-container"]]
    assert not any("volume" in command for _, command in host.calls)
    assert "NORA_INSTAGRAM_WRITE_TOKEN" not in (
        model["services"]["instagram-bridge"]["environment"])
    host.deploy(ON)
    assert not host.stage("social-write-remove-containers")


@DOCKER_CLI
@pytest.mark.parametrize("missing", sorted(CREDENTIALS))
def test_a_missing_credential_refuses_the_release_before_anything_changes(
    host: Host, missing: str,
) -> None:
    del host.credentials[missing]
    with pytest.raises(subprocess.CalledProcessError) as refused:
        host.deploy(ON)
    assert missing in refused.value.stderr.decode()
    assert not host.stage("recreate")
    assert not (host.control / "release-attempt.json").exists()


@DOCKER_CLI
def test_going_back_to_a_release_without_the_bridge_removes_it(host: Host) -> None:
    del host.tree["x-nora-social-write"]
    host.running = ["generated-container"]
    assert "social-write" not in host.deploy(ON)["services"]
    assert host.stage("social-write-remove-containers")


def test_a_loose_switch_is_refused() -> None:
    assert komodo_deploy.social_settings({}, "actions") == {}
    with pytest.raises(ValueError, match="boolean"):
        komodo_deploy.social_settings({"social": {"actions": {"enabled": "true"}}}, "actions")
