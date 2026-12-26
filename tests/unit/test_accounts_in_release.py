"""The social bridge on the accounts sandbox in a release: the installed wrapper runs it only while
`[social.accounts]` is enabled, and an installation with it off is what it was before."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from nora.web.v1.services import issue_service_credential
from scripts import komodo_deploy
from tests.unit.test_installed_ory import DOCKER_CLI
from tests.unit.test_social_write_in_release import Host

OFF, ON = "[social.accounts]\nenabled = false\n", "[social.accounts]\nenabled = true\n"


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    it = Host(tmp_path, monkeypatch)
    (nora, known), (bridge, bridge_known) = issue_service_credential(), issue_service_credential()
    it.credentials |= {
        "SOCIAL_BRIDGE_CREDENTIAL": nora, "SOCIAL_BRIDGE_RECOGNISER": known,
        "ACCOUNTS_SANDBOX_CREDENTIAL": bridge, "ACCOUNTS_SANDBOX_RECOGNISER": bridge_known}
    return it


@DOCKER_CLI
def test_switched_on_it_adds_the_bridge_and_each_holds_only_its_own(host: Host) -> None:
    without = host.deploy(OFF)
    assert "social-bridge" not in without["services"]
    model = host.deploy(ON)
    bridge = model["services"].pop("social-bridge")
    assert bridge["image"] == host.manifest["services"]["nora"]
    assert "ports" not in bridge and set(bridge["networks"]) == {"nora"}
    given, held = bridge["environment"], host.credentials
    [state] = bridge["volumes"]
    assert (state["type"], state["target"]) == ("volume", given["NORA_SOCIAL_BRIDGE_STATE_DIR"])
    assert given["NORA_ACCOUNTS_SANDBOX_CREDENTIAL"] == held["ACCOUNTS_SANDBOX_CREDENTIAL"]
    assert given["NORA_SOCIAL_BRIDGE_RECOGNISER"] == held["SOCIAL_BRIDGE_RECOGNISER"]
    assert held["SOCIAL_BRIDGE_CREDENTIAL"] not in given.values()
    nora = model["services"]["nora"]["environment"]
    assert nora["SOCIAL_BRIDGE_CREDENTIAL"] == held["SOCIAL_BRIDGE_CREDENTIAL"]
    assert held["ACCOUNTS_SANDBOX_CREDENTIAL"] not in nora.values()
    assert model["services"] == without["services"]
    for stage in ("pull", "recreate"):
        [command] = host.stage(stage)
        assert "social-bridge" in command


@DOCKER_CLI
@pytest.mark.parametrize("missing", ["SOCIAL_BRIDGE_RECOGNISER", "ACCOUNTS_SANDBOX_CREDENTIAL"])
def test_a_missing_credential_refuses_the_release_before_anything_changes(
    host: Host, missing: str,
) -> None:
    del host.credentials[missing]
    with pytest.raises(subprocess.CalledProcessError):
        host.deploy(ON)
    assert not host.stage("recreate")


@DOCKER_CLI
def test_switching_it_off_removes_the_container(host: Host) -> None:
    host.running = ["generated-container"]
    host.deploy(OFF)
    assert host.stage("accounts-remove-containers") == [
        ["docker", "rm", "-f", "generated-container"]]


def test_a_loose_switch_is_refused() -> None:
    assert komodo_deploy.social_settings({}, "accounts") == {}
    with pytest.raises(ValueError, match="boolean"):
        komodo_deploy.social_settings({"social": {"accounts": {"enabled": "true"}}}, "accounts")
