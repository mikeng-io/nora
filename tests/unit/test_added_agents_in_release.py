"""A release on a host with more than one agent: the installed wrapper brings the first one there as
it always did, then every other, each by itself."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from scripts import komodo_deploy
from scripts.instance import cli, share
from scripts.instance.beside import keep_installed
from scripts.instance.docker import StepError
from scripts.instance.record import Agent, Installation, RefusedError
from tests.unit.test_installed_ory import DOCKER_CLI
from tests.unit.test_portal_in_release import PROJECT, Host

OWNER = "postgresql+asyncpg://nora_owner:generated@db:5432/nora"


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    made = Host(tmp_path, monkeypatch)
    made.configure("[api.public]\nenabled = false\n")
    clone = tmp_path / "clone"
    clone.mkdir()
    (clone / "compose.json").write_text(json.dumps(made.tree))
    (clone / "release.json").write_text(json.dumps(made.manifest))
    (made.control / "instance").mkdir()
    monkeypatch.chdir(clone)
    monkeypatch.setenv("NORA_DEPLOY_LOCKED", "1")
    monkeypatch.setattr("sys.argv", [
        "komodo_deploy.py", "--runtime-root", str(made.runtime), "--project", PROJECT, "--",
        "docker", "compose", "-p", PROJECT, "-f", "compose.json", "up", "-d"])
    return made


def _agents(host: Host, **steps: str) -> None:
    home = Installation(root=host.runtime, project=PROJECT, compose=Path("compose.json"),
                        control=host.control)
    for name, wanted in steps.items():
        Agent(home=home, name=name, address=f"https://{name}.example", port=1, metrics_port=2,
              subnet="10.213.0.0/24", step="up", wanted=wanted).save()


@pytest.fixture
def brought(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Which agents were brought to the release. `bad` does not come up."""
    names: list[str] = []

    def bring_up(agent: Agent, _release: Any) -> None:
        names.append(agent.name)
        if agent.name == "bad":
            raise StepError("start failed")

    monkeypatch.setattr(cli, "bring_up", bring_up)
    monkeypatch.setattr(share, "keep_open", lambda *_: None)
    monkeypatch.setattr("scripts.instance.beside.Release", lambda home: type(
        "Release", (), {"called": "this one", "home": home})())
    return names


@DOCKER_CLI
def test_on_a_host_with_one_agent_a_deployment_does_what_it_did(host, brought):
    komodo_deploy.main()
    calls = list(host.calls)
    (host.control / "instance").rmdir()  # as on a host whose installed files are older
    host.calls.clear()
    komodo_deploy.main()
    assert [stage for stage, _ in calls] == [stage for stage, _ in host.calls]
    assert "migrate" not in {stage for stage, _ in calls}
    assert brought == []


@DOCKER_CLI
def test_where_the_schema_has_an_owner_a_release_migrates_as_it_before_anything_is_replaced(
    host, brought,
):
    host.credentials["NORA_OWNER_DATABASE_URL"] = OWNER
    host.configure("[api.public]\nenabled = false\n")
    komodo_deploy.main()
    order = [stage for stage, _ in host.calls]
    assert order.index("config-validation") < order.index("migrate") < order.index("recreate")
    [command] = host.stage("migrate")
    assert command[-4:] == ["nora", "--config", "config.toml", "migrate"]
    assert OWNER not in " ".join(command) and host.given["migrate"] == {"DATABASE_URL": OWNER}


@DOCKER_CLI
def test_one_agent_that_fails_holds_up_no_other_and_is_told(host, brought, capsys):
    _agents(host, bad="up", tim="up", asleep="stopped")
    with pytest.raises(SystemExit, match="an added agent is not on this release"):
        komodo_deploy.main()
    assert brought == ["bad", "tim"]
    assert "FAILED: bad: start failed" in capsys.readouterr().err
    assert (host.control / "release-deploy.json").exists()  # the first agent is on the release


@DOCKER_CLI
def test_where_the_deployment_may_not_write_the_folder_of_the_others_it_says_so(
    host, brought, capsys, monkeypatch,
):
    _agents(host, tim="up", asleep="stopped")
    monkeypatch.setattr("scripts.instance.beside.os.access", lambda *_: False)
    with pytest.raises(SystemExit, match="an added agent is not on this release"):
        komodo_deploy.main()
    assert brought == [] and (host.control / "release-deploy.json").exists()
    assert "instances is read-only here" in capsys.readouterr().err


@DOCKER_CLI
def test_a_broken_program_for_the_others_never_holds_up_the_first_agent(host, monkeypatch):
    def broken(_name: str) -> None:
        raise ModuleNotFoundError("half copied")

    monkeypatch.setattr(komodo_deploy.importlib, "import_module", broken)
    with pytest.raises(ModuleNotFoundError):
        komodo_deploy.main()
    assert (host.control / "release-deploy.json").exists()
    assert not (host.control / "release-attempt.json").exists()


@DOCKER_CLI
@pytest.mark.parametrize("fault", [RuntimeError("no"), SystemExit("not healthy")])
def test_the_first_agent_that_fails_holds_up_no_other_and_is_still_told(
    host, brought, monkeypatch, fault,
):
    _agents(host, tim="up")

    def apply(*_: Any) -> None:
        raise fault

    monkeypatch.setattr(komodo_deploy, "apply_release", apply)
    with pytest.raises(type(fault)):
        komodo_deploy.main()
    assert brought == ["tim"]


def test_a_release_that_failed_on_an_agent_is_not_tried_on_it_again_by_itself(host, brought):
    _agents(host, tim="up")
    made = host.runtime / "instances/tim/.made"
    made.mkdir()
    (made / "failed.json").write_text(json.dumps({"release": "this one"}))
    home = Installation(root=host.runtime, project=PROJECT, compose=Path("compose.json"),
                        control=host.control)
    release = type("Release", (), {"called": "this one"})()
    assert "failed before" in cli.bring_all(home, release)[0]
    assert brought == []
    assert cli.bring_all(home, release, again=True) == []
    assert brought == ["tim"]


RELEASE = type("Release", (), {"model": {"services": {}}})()


def _home(tmp_path: Path, **more: Any) -> Installation:
    return Installation(root=tmp_path, project="nora", compose=tmp_path / "c", control=tmp_path,
                        **more)


@pytest.mark.parametrize("before", ["elsewhere", None])
def test_on_a_host_with_releases_the_way_back_is_not_blocked_by_the_attempt_it_undoes(
    tmp_path, monkeypatch, before,
):
    home = _home(tmp_path, manifest={"version": "v1"})
    monkeypatch.delenv("NORA_RUNTIME_ROOT", raising=False)
    if before:
        monkeypatch.setenv("NORA_RUNTIME_ROOT", before)
    attempt = tmp_path / "release-attempt.json"

    def fails(*_: Any) -> None:
        assert os.environ["NORA_RUNTIME_ROOT"] == str(tmp_path)
        attempt.write_text("{}")
        raise RuntimeError("not healthy")

    monkeypatch.setitem(__import__("sys").modules, "komodo_deploy",
                        type("wrapper", (), {"apply_release": staticmethod(fails)}))
    with pytest.raises(RuntimeError):
        cli.first_restart(home, RELEASE)()
    assert not attempt.exists() and os.environ.get("NORA_RUNTIME_ROOT") == before
    # One that a release left is the operator's to settle, before anything is changed.
    attempt.write_text("{}")
    with pytest.raises(RefusedError, match="not settled"):
        cli.first_restart(home, RELEASE)
    assert attempt.exists()
    # One that this step left when it was killed is its own, and in nobody's way.
    share.note(home).parent.mkdir()
    share.note(home).write_text('{"restarting": true}')
    with pytest.raises(RuntimeError, match="not healthy"):
        cli.first_restart(home, RELEASE)()


def test_the_installed_files_say_which_installation_and_release_this_is(tmp_path):
    compose = tmp_path / "compose.json"
    compose.write_text('{"services": {}}')
    keep_installed(tmp_path / "runtime", "nora", tmp_path, compose)
    assert json.loads((tmp_path / cli.INSTALLED).read_text()) == {
        "root": str(tmp_path / "runtime"), "project": "nora"}
    assert (tmp_path / cli.INSTALLED_COMPOSE).read_text() == '{"services": {}}'
