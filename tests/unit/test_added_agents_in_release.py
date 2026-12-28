"""A release on a host with more than one agent: the installed wrapper brings the first one there as
it always did, then every other, each by itself."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import komodo_deploy
from scripts.instance import cli
from scripts.instance.beside import keep_installed
from scripts.instance.docker import StepError
from scripts.instance.record import Agent, Installation
from tests.unit.test_installed_ory import DOCKER_CLI
from tests.unit.test_portal_in_release import ON, PROJECT, Host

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


def test_the_installed_files_say_which_installation_and_release_this_is(tmp_path):
    compose = tmp_path / "compose.json"
    compose.write_text('{"services": {}}')
    keep_installed(tmp_path / "runtime", "nora", tmp_path, compose)
    assert json.loads((tmp_path / cli.INSTALLED).read_text()) == {
        "root": str(tmp_path / "runtime"), "project": "nora"}
    assert (tmp_path / cli.INSTALLED_COMPOSE).read_text() == '{"services": {}}'


def test_a_note_that_cannot_be_written_is_told_and_leaves_the_release_as_it_is(
    tmp_path, monkeypatch, capsys,
):
    compose = tmp_path / "compose.json"
    compose.write_text("{}")

    def full(*_: Any, **__: Any) -> None:
        raise OSError("no space")
    monkeypatch.setattr("scripts.instance.beside.write_private", full)
    keep_installed(tmp_path / "runtime", "nora", tmp_path, compose)
    assert "does not say which release runs (OSError)" in capsys.readouterr().err


@DOCKER_CLI
@pytest.mark.parametrize("prepared", [False, True])
def test_the_first_agents_door_can_tell_who_is_here_once_it_is_prepared(host, prepared):
    host.configure(ON)
    told = host.runtime / "instances/.neighbours"
    if prepared:
        told.mkdir(parents=True)
    komodo_deploy.main()
    door = host.models[-1]["services"]["public-door"]
    mounts = [(one["source"], one["read_only"]) for one in door["volumes"]
              if one["target"] == "/app/instances"]
    assert mounts == ([(str(told), True)] if prepared else [])


@DOCKER_CLI
@pytest.mark.parametrize("refused", [False, True])
def test_what_a_killed_deployment_made_and_did_not_start_goes_first_and_fails_no_release(
    host, refused,
):
    """Beside it Compose's next `up` may start nothing (seen on 5.5.0 and 5.8.1). What runs is
    left to `up`, a job that is made on purpose stays, and so does one by hand or of a command."""
    host.unstarted = ["0123456789ab_nora nora", "ory-provision ory-provision", "by-hand "]
    host.refuses_to_remove = refused
    komodo_deploy.main()
    done = [command[1:] for stage, command in host.calls
            if stage == "recreate" or command[1] in ("stop", "rm", "rename", "start")]
    assert done[0] == ["rm", "0123456789ab_nora"] and "up" in done[1]
    [asked] = [command for _, command in host.calls if "status=created" in command]
    assert "label=com.docker.compose.oneoff=False" in asked
    assert (host.control / "release-deploy.json").exists()
