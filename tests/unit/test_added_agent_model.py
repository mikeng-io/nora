"""An added agent as Compose starts it, and its files: the release's own model once more, with
nothing of the first agent in it. Compose reads the real file; no server is asked."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from nora.config import load
from nora.config_api import OtherAgentConfig
from scripts.instance import cli, files, model, neighbours, queue, share
from scripts.instance import release as release_module
from scripts.instance.docker import StepError
from scripts.instance.record import Agent, Installation, RefusedError, check_name, write_private
from tests.unit.test_installed_ory import DOCKER_CLI

ROOT = Path(__file__).resolve().parents[2]
#: Every network an agent can have, as if each shared part ran.
ALL = {*model.OWN, *model.SHARED}


@pytest.fixture
def home(tmp_path: Path) -> Installation:
    return Installation(root=tmp_path, project="nora", compose=ROOT / "docker-compose.yml",
                        control=tmp_path / "control")


def _agent(home: Installation, name: str = "tim", **more: Any) -> Agent:
    return Agent(**{"home": home, "name": name, "address": f"https://{name}.example",
                    "port": 3402, "metrics_port": 9200, "subnet": "10.213.0.0/24", **more})


@pytest.fixture(scope="module")
def release(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is required")
    root = tmp_path_factory.mktemp("release")
    return model.released(Installation(root=root, project="nora", control=root,
                                       compose=ROOT / "docker-compose.yml"))


def _render(release: dict[str, Any], agent: Agent, **named: set[str]) -> dict[str, Any]:
    return model.render(release, agent, networks=ALL, named=named)


@pytest.mark.parametrize("name", ["", "Tim", "tim_two", "-tim", "tim-", "a--b", "x" * 21, "nora",
                                  "db", "redis", "signal-two", "restoring", "kratos-x", "1tim",
                                  "tim-main", "tim-owner"])
def test_a_name_that_reads_as_a_part_of_the_first_agent_or_of_nothing_is_refused(name):
    with pytest.raises(RefusedError):
        check_name(name)


def test_a_plain_name_is_taken():
    assert [check_name(name) for name in ("tim", "tim-two", "a1")] == ["tim", "tim-two", "a1"]


@pytest.mark.parametrize("platforms", [[], ["signal", "discord", "whatsapp", "instagram"]])
def test_every_name_in_the_model_is_the_agents_own(release, home, platforms):
    agent = _agent(home, platforms=platforms)
    made = _render(release, agent)
    running = {name: made["services"][name] for name in model.services(agent)}
    assert set(running) == {*model.CORE, *model.ISSUER, *(f"{one}-bridge" for one in platforms),
                            *(["bridge-projection"] if platforms else [])}
    assert {one["container_name"] for one in running.values()} == {
        f"nora-tim-{name}" for name in running}
    assert all(one["labels"]["io.nora.instance"] == "nora-tim" for one in made["services"].values())
    assert all(one == {"external": True, "name": f"nora-tim-{name}"}
               for name, one in made["networks"].items())
    outside = [mount.split(":")[0] for one in made["services"].values()
               for mount in one.get("volumes", []) if mount.startswith("/")]
    assert outside and all(source.startswith(f"{agent.folder}/") for source in outside)
    ports = [port for one in made["services"].values() for port in one.get("ports", [])]
    assert sorted(ports) == ["127.0.0.1:3402:8080", "127.0.0.1:9200:9100"]


def test_no_process_is_given_what_would_open_a_servers_every_part(release, home):
    agent = _agent(home, platforms=["signal", "discord", "whatsapp", "instagram"])
    made = _render(release, agent, nora={"RUSTFS_ACCESS"})
    text = json.dumps(made)
    assert "RUSTFS_ROOT" not in text
    assert "$POSTGRES_PASSWORD" not in text and "{POSTGRES_PASSWORD" not in text
    assert "nq-consumer:" not in text and "nq-producer:" not in text
    environment = {name: one["environment"] for name, one in made["services"].items()}
    assert environment["nora"]["DATABASE_URL"] == "${NORA_MAIN_DATABASE_URL:?}"
    assert environment["public-door"]["DATABASE_URL"] == "${NORA_DOOR_DATABASE_URL:?}"
    assert environment["nora"]["RUSTFS_ACCESS"] == "${RUSTFS_ACCESS:-}"
    asked = {name for name, one in environment.items() if "NORA_OWNER_DATABASE_URL" in str(one)}
    assert not asked
    for platform in agent.platforms:
        ours = environment[f"{platform}-bridge"]
        assert ours["DATABASE_URL"] == f"${{NORA_{platform.upper()}_BRIDGE_DATABASE_URL:?}}"
        assert ours["NORA_REDIS_URL"].startswith("redis://nq-tim-producer:")
        assert ours["NORA_QUEUE_PREFIX"] == "nq-tim:"


def test_a_part_meets_only_whom_it_calls(release, home):
    agent = _agent(home, platforms=["signal", "discord", "whatsapp", "instagram"])
    on = {name: set(one["networks"]) for name, one in _render(release, agent)["services"].items()}
    assert on["portal"] == {"portal"}
    assert on["portal-relay"] == {"portal", "portal-front"}
    assert on["kratos"] == {"ory", "db-ory"} and on["hydra"] == {"ory-issuer", "db-ory"}
    assert on["keto"] == {"ory", "keto-read", "db-ory"}
    for platform in agent.platforms:
        assert on[f"{platform}-bridge"] == {"nora", "db", "queue"}
    assert on["bridge-projection"] == {"nora", "keto-read", "db"}
    assert "queue" not in on["public-door"]
    assert on["kratos-migrate"] == on["keto-migrate"] == {"db-ory"}
    # A shared part that does not run has no network, and nobody waits for it.
    fewer = model.render(release, agent, networks=ALL - {"speech", "reader"}, named={})
    assert not {"speech", "reader"} & set(fewer["services"]["nora"]["networks"])


def test_a_listener_that_asks_for_nothing_binds_to_its_own_network_alone(release, home):
    made = _render(release, _agent(home))["services"]
    for name, network, alias, port in (("kratos", "ory", "kratos-admin", 4434),
                                       ("hydra", "ory-issuer", "hydra-admin", 4445)):
        assert made[name]["environment"]["SERVE_ADMIN_HOST"] == alias
        assert made[name]["networks"][network] == {"aliases": [alias]}
        assert f"{alias}:{port}" in json.dumps(made[name]["healthcheck"])


def test_an_agent_on_this_machine_alone_has_no_issuer(release, home):
    agent = _agent(home, address="http://localhost:3402")
    made = _render(release, agent)
    assert not {"hydra", "hydra-migrate", "portal-issuer"} & set(made["services"])
    assert "ory-issuer" not in made["networks"]


def test_its_keto_is_made_anew_when_a_release_brings_other_permissions(release, home):
    changed = copy.deepcopy(release)
    changed["x-nora-ory"]["configs"]["ory-namespaces"]["content"] += "// one rule more"
    told = [{name: one["labels"].get("io.nora.files")
             for name, one in _render(given, _agent(home))["services"].items()}
            for given in (release, changed)]
    assert {name for name in told[0] if told[0][name] != told[1][name]} == {"keto", "keto-migrate"}


def test_every_line_span_and_count_says_whose_it_is_and_the_first_agent_says_nothing(release, home):
    made = _render(release, _agent(home, platforms=["whatsapp"]))["services"]
    assert {one["environment"]["OTEL_RESOURCE_ATTRIBUTES"] for one in made.values()} == {
        "service.namespace=tim"}
    assert "OTEL_RESOURCE_ATTRIBUTES" not in json.dumps(release)


# --- its files ---


def _settings(agent: Agent, monkeypatch: pytest.MonkeyPatch, *, helpers: bool = True) -> str:
    monkeypatch.setattr(files, "server", lambda _project, _service: "it runs" if helpers else None)
    return files.settings(agent, "A" * 43 + "=", "Tim")


@pytest.mark.parametrize("helpers", [True, False])
@pytest.mark.parametrize(("address", "issuer"), [
    ("https://tim.example", "https://tim.example"), ("http://localhost:3402", "")])
def test_the_settings_it_is_given_are_ones_the_release_starts_with(
    home, monkeypatch, tmp_path, address, issuer, helpers,
):
    agent = _agent(home, address=address, platforms=["signal", "discord", "whatsapp", "instagram"])
    text = _settings(agent, monkeypatch, helpers=helpers) + "".join(
        files._platform(agent, one) for one in agent.platforms if one != "signal")
    (tmp_path / "config.toml").write_text(text)
    (tmp_path / "policy.toml").write_text('default = "deny"\n')
    (tmp_path / "identity.toml").write_text("")
    for name in re.findall(r'_env = "(\w+)"', text):
        monkeypatch.setenv(name, "generated-value-of-some-length")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE=")
    config = load(tmp_path / "config.toml", reads_settings=False)
    assert config.api.public.portal_origin == address
    assert config.api.public.url == issuer
    assert config.custody.instance == "tim"
    assert config.store.migrate_at_start is False
    assert config.media.rustfs.bucket == "nora-tim-media"


def test_its_first_page_is_the_releases_own_with_its_name_and_its_words(home, monkeypatch):
    agent = _agent(home)
    released = (ROOT / "nora/doctrine/core/identity.md").read_text()
    monkeypatch.setattr(files, "docker", lambda *_words, **_more: released)
    agent.folder.mkdir(parents=True)
    (agent.folder / "seed.md").write_text("---\nname: Tim \\1\n---\nYou look after a garden.\n")
    files.write_seed(agent, "image")
    page = model.seed_file(agent).read_text()
    assert 'display_name: "Tim \\\\1"' in page and "You look after a garden." in page
    law = released.split("\n# ")[2:]
    assert law and page.split("\n# ")[2:] == law
    assert files.name_in_seed(agent) == "Tim \\1"


# --- what the others are told, and the first agent's own files ---


def _reads_as_the_release_does(_image: str, *words: str, step: str, options: Any) -> str:
    """What `nora config validate` says of the other agents in a file, without the image."""
    tried = Path(next(one for one in options if one.endswith(":ro")).split(":")[0])
    others = tomllib.loads(tried.read_text()).get("api", {}).get("instances", {})
    for one in others.values():
        OtherAgentConfig.model_validate(one)
    return ""


def _host(home: Installation, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    restarted: list[str] = []
    monkeypatch.setattr(neighbours, "server", lambda project, _service: f"{project} door")
    monkeypatch.setattr(files, "in_image", _reads_as_the_release_does)
    monkeypatch.setattr(neighbours, "docker",
                        lambda *words, step: restarted.append(words[-1]))
    (home.root / "config.toml").write_text(
        '[api.public]\nenabled = true\nportal_origin = "https://first.example"\n# mine\n')
    for name, wanted in (("tim", "up"), ("bob", "stopped")):
        agent = _agent(home, name, step="up", wanted=wanted)
        agent.save()
        (agent.folder / "config.toml").write_text(f'[agent]\nname = "{name}"\n')
        (agent.folder / "seed.md").write_text(f'---\nname: {name} "the" 🐉 陳\n---\n')
    return restarted


def test_each_agent_is_told_the_others_that_run_and_only_their_names_and_addresses(
    home, monkeypatch,
):
    restarted = _host(home, monkeypatch)
    before = (home.root / "config.toml").read_text()
    assert neighbours.tell_all(home, "image") == []
    told = tomllib.loads((home.root / "config.toml").read_text())["api"]["instances"]
    assert told == {"tim": {"name": 'tim "the" 🐉 陳', "url": "https://tim.example"}}
    theirs = files.toml(home.folder("tim") / "config.toml")["api"]["instances"]
    assert theirs == {"nora": {"name": "Nora", "url": "https://first.example"}}
    assert "api" not in files.toml(home.folder("bob") / "config.toml")
    assert sorted(restarted) == ["nora door", "nora-tim door"]
    # Said again, nothing is written and nobody is restarted.
    neighbours.tell_all(home, "image")
    assert len(restarted) == 2
    gone = home.agent("tim")
    gone.wanted = "stopped"
    gone.save()
    neighbours.tell_all(home, "image")
    assert (home.root / "config.toml").read_text() == before


@pytest.mark.parametrize("name", ["", " ", "x" * 65, "a\tb", "a\x7fb"])
def test_a_name_that_no_settings_take_never_reaches_a_file(home, monkeypatch, name):
    _host(home, monkeypatch)
    before = (home.root / "config.toml").read_text()
    with pytest.raises(RefusedError):
        files.check_called(name)
    # The operator wrote it into the seed later: the others are told the name it has at the host.
    (home.folder("tim") / "seed.md").write_text(f"---\nname: {name}\n---\n")
    neighbours.tell_all(home, "image")
    told = tomllib.loads((home.root / "config.toml").read_text())["api"]["instances"]["tim"]
    assert told["name"] == "tim" and before.rstrip() in (home.root / "config.toml").read_text()


def test_settings_that_the_release_does_not_accept_never_replace_the_ones_that_run(
    home, monkeypatch,
):
    restarted = _host(home, monkeypatch)
    before = (home.root / "config.toml").read_text()

    def refuses(*_: Any, **__: Any) -> str:
        raise StepError("check the new settings failed")

    monkeypatch.setattr(files, "in_image", refuses)
    with pytest.raises(StepError):
        neighbours.tell_all(home, "image")
    monkeypatch.setattr(files, "in_image", _reads_as_the_release_does)
    monkeypatch.setattr(files, "in_toml", json.dumps)  # an emoji in two halves, as JSON has it
    with pytest.raises(ValueError):
        neighbours.tell_all(home, "image")
    assert (home.root / "config.toml").read_text() == before
    assert not list(home.root.glob(".config*")) and "nora door" not in restarted


def test_every_secret_and_setting_is_read_back_before_it_stands(home, monkeypatch, tmp_path):
    agent = _agent(home)
    files.keep_secrets(agent, A='one "two" 🐉')
    assert files.secrets_of(agent) == {"A": 'one "two" 🐉'}
    monkeypatch.setattr(files, "in_toml", lambda text: '"other"')
    with pytest.raises(ValueError, match="stays as it is"):
        files.keep_secrets(agent, A="two")
    assert files.secrets_of(agent) == {"A": 'one "two" 🐉'}


def test_the_first_agents_lines_go_in_and_out_of_its_file_and_leave_the_rest(home):
    path = home.root / ".env"
    path.write_text("A=1\nB='two words'\n")
    path.chmod(0o640)
    share._write_lines(home, {"NORA_MAIN_DATABASE_URL": "x"})
    share._write_lines(home, {"NORA_MAIN_DATABASE_URL": "y"})
    share._write_lines(home, {"NORA_FILES_USER": "z=1"})
    assert "NORA_FILES_USER=z=1\nNORA_MAIN_DATABASE_URL=y\n" in path.read_text()
    assert path.read_text().count("NORA_MAIN_DATABASE_URL") == 1
    assert "NORA_MAIN_DATABASE_URL=y" in path.read_text() and path.stat().st_mode & 0o777 == 0o640
    assert share._without_block(path.read_text()) == "A=1\nB='two words'\n"


def test_what_root_writes_for_a_release_stays_the_operators(tmp_path, monkeypatch):
    given = []
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("os.chown", lambda path, uid, gid: given.append((path.name, uid, gid)))
    write_private(tmp_path / "failed" / "start.log", "words")
    mine = tmp_path.stat()
    assert given == [("failed", mine.st_uid, mine.st_gid), (".start.log.new", mine.st_uid,
                                                            mine.st_gid)]
    assert (tmp_path / "failed" / "start.log").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("address", [
    "http://tim.example", "https://tim.example/x", "https://", "https://u:p@tim.example",
    "https://first.example:8443", "https://bob.example", "tim.example"])
def test_an_address_is_a_host_name_that_no_other_agent_has(home, monkeypatch, address):
    _host(home, monkeypatch)
    with pytest.raises(RefusedError):
        cli.check_address(home, "tim", address)
    assert cli.check_address(home, "tim", "https://Tim.example/") == "https://tim.example"


@DOCKER_CLI
def test_redis_starts_with_the_first_agents_users_and_then_the_others(release, home):
    redis = release["services"]["redis"]
    part = queue.shared_part(home, redis)["services"]["redis"]
    [*_, was], [*_, now] = redis["entrypoint"], part["entrypoint"]
    assert now.replace("sh /agents/gather start && ", "") == was
    assert now.index("users.acl") < now.index("/agents/gather") < now.index("redis-server")
    with pytest.raises(RefusedError):
        queue.shared_part(home, {"entrypoint": ["sh", "-c", "exec redis-server"]})


# --- where it is run ---


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of a release host's wrapper, with the program and an installation beside it."""
    control, root = tmp_path / "wrapper", tmp_path / "runtime"
    control.mkdir(mode=0o700)
    root.mkdir()
    (root / "docker-compose.yml").write_text("services: {}\n")
    (control / "release-deploy.json").write_text('{"version": "v1", "commit": "c"}')
    (control / cli.INSTALLED).write_text(json.dumps({"root": str(root), "project": "nora"}))
    monkeypatch.setattr(cli, "HERE", control)
    return root


def test_a_release_host_is_one_also_where_its_folder_is_named(program, tmp_path):
    for named_root in (None, program):
        found = cli.installation(named_root, None, None)
        assert found.manifest == {"version": "v1", "commit": "c"}
        assert (found.root, found.control) == (program, cli.HERE)
    for other in ((tmp_path, None, None), (None, "else", None), (None, None, tmp_path / "c")):
        with pytest.raises(RefusedError, match="is of the installation"):
            cli.installation(*other)
    (cli.HERE / cli.INSTALLED).unlink()
    with pytest.raises(RefusedError, match="deploy once"):
        cli.installation(program, None, None)


def test_a_first_agent_that_came_with_a_release_is_not_changed_from_a_checkout(home, monkeypatch):
    monkeypatch.setattr(cli, "server", lambda *_: "nora")
    monkeypatch.setattr(cli, "inspect", lambda *_: [{"Config": {"Image": "r/nora@sha256:0"}}])
    with pytest.raises(RefusedError, match="came with a release"), cli.held(home):
        pass


def test_whoever_may_not_write_what_it_changes_is_told_before_anything(
    program, monkeypatch, tmp_path,
):
    home = cli.installation(None, None, None)
    real = os.access
    monkeypatch.setattr("os.access", lambda path, mode: path != cli.HERE and real(path, mode))
    with pytest.raises(RefusedError, match="sudo"), cli.held(home):
        pass


def test_the_deploys_lock_is_only_read_for_it_may_be_somebody_elses(program, monkeypatch, tmp_path):
    """In a sticky folder Linux refuses even root an `open` that could make the file, where another
    owns it (fs.protected_regular). So none may ask to make it or to write it."""
    lock = tmp_path / "nora-deploy.lock"
    lock.write_text("")
    lock.chmod(0o444)
    monkeypatch.setattr(cli, "_LOCKS", ("/nowhere/lock", str(lock)))
    asked = []
    sys.addaudithook(lambda event, given: asked.append(given[2]) if watching and event == "open"
                     and str(given[0]) == str(lock) else None)
    watching = [1]
    home = cli.installation(None, None, None)
    with cli.held(home), pytest.raises(RefusedError, match="a deployment"), cli.held(home):
        pass
    watching.clear()
    assert asked and not any(
        flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_APPEND) for flags in asked)
    assert not (program / "instances" / ".lock").exists()


def test_two_installations_on_one_docker_each_touch_only_their_own_agent(home, monkeypatch):
    """Both have a `tim`. Docker is asked for what carries the whole name."""
    asked: list[str] = []
    monkeypatch.setattr(release_module, "labelled", lambda _kind, label: asked.append(label) or [])
    monkeypatch.setattr(model, "labelled", lambda _kind, label: asked.append(label) or [])
    other = Installation(root=home.root, project="second", compose=home.compose,
                         control=home.control)
    for one in (_agent(home), _agent(other)):
        release_module.stop(one)
    assert set(asked) == {"io.nora.instance=nora-tim", "io.nora.instance=second-tim"}
