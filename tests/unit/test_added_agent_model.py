"""An added agent as Compose starts it, and its files: the release's own model once more, with
nothing of the first agent in it. Compose reads the real file; no server is asked."""

from __future__ import annotations

import copy
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from nora.app.instances_api import _others
from nora.config import load
from scripts.instance import cli, files, model, neighbours, objects, prepare
from scripts.instance import postgres as postgres_module
from scripts.instance import release as release_module
from scripts.instance.docker import StepError
from scripts.instance.record import (
    TOLD,
    Agent,
    Installation,
    RefusedError,
    check_name,
    write_private,
)
from scripts.komodo_deploy import Issuer
from tests.unit.earlier_release import give_keto
from tests.unit.test_installed_ory import DOCKER_CLI

ROOT = Path(__file__).resolve().parents[2]
#: Every network an agent can have, as if each shared part ran.
ALL = {*model.OWN, *model.SHARED, model.EARLIER_NETWORK}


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


def test_the_public_door_of_an_added_agent_reaches_the_embedder(release, home):
    """It asks what the words of a query mean, as the release's own door does."""
    made = _render(release, _agent(home))["services"]
    assert all("embedder" in made[name]["networks"] for name in ("nora", "public-door"))
    assert model.SHARED["embedder"] == ("embedder", ("nora", "public-door"))


def test_shared_networks_keep_their_original_subnets_after_queue_removal(home, monkeypatch):
    created: dict[str, str] = {}

    def fake_docker(*args: str, **_kwargs: Any) -> str:
        if args[:2] == ("network", "create"):
            subnet = args[args.index("--subnet") + 1]
            created[args[-1]] = subnet
        return ""

    monkeypatch.setattr(model, "labelled", lambda *_a, **_k: [])
    monkeypatch.setattr(model, "server", lambda _proj, svc: f"nora-{svc}")
    monkeypatch.setattr(model, "docker", fake_docker)
    monkeypatch.setattr(model, "_join", lambda *_a, **_k: None)

    model.make_networks(_agent(home), earlier=False)
    # Slot 8 belonged to the retired `queue` network (`10.213.0.128/28`); `files` must keep slot 9.
    assert "nora-tim-queue" not in created
    # Slot 2 is an earlier release's, and only that one has it.
    assert "nora-tim-keto-read" not in created
    assert created["nora-tim-ory-issuer"] == "10.213.0.48/28"
    assert created["nora-tim-db-ory"] == "10.213.0.112/28"
    assert created["nora-tim-files"] == "10.213.0.144/28"
    before = dict(created)
    model.make_networks(_agent(home), earlier=True)
    assert created == {**before, "nora-tim-keto-read": "10.213.0.32/28"}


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
    outside.remove(str(home.neighbours))
    assert outside and all(source.startswith(f"{agent.folder}/") for source in outside)
    ports = [port for one in made["services"].values() for port in one.get("ports", [])]
    assert sorted(ports) == ["127.0.0.1:3402:8080", "127.0.0.1:9200:9100"]


def test_no_process_is_given_what_would_open_a_servers_every_part(release, home):
    agent = _agent(home, platforms=["signal", "discord", "whatsapp", "instagram"])
    made = _render(release, agent, nora={"RUSTFS_ACCESS"})
    text = json.dumps(made)
    assert "RUSTFS_ROOT" not in text
    assert "$POSTGRES_PASSWORD" not in text and "{POSTGRES_PASSWORD" not in text
    environment = {name: one["environment"] for name, one in made["services"].items()}
    assert environment["nora"]["DATABASE_URL"] == "${NORA_MAIN_DATABASE_URL:?}"
    assert environment["public-door"]["DATABASE_URL"] == "${NORA_DOOR_DATABASE_URL:?}"
    assert environment["nora"]["RUSTFS_ACCESS"] == "${RUSTFS_ACCESS:-}"
    asked = {name for name, one in environment.items() if "NORA_OWNER_DATABASE_URL" in str(one)}
    assert not asked
    for platform in agent.platforms:
        ours = environment[f"{platform}-bridge"]
        assert ours["DATABASE_URL"] == f"${{NORA_{platform.upper()}_BRIDGE_DATABASE_URL:?}}"
        assert ours["NORA_BRIDGE_INTAKE_URL"] == "${NORA_BRIDGE_INTAKE_URL:-http://nora:9110}"
        assert ours["NORA_BRIDGE_INTAKE_CREDENTIAL"] == (
            f"${{{platform.upper()}_BRIDGE_INTAKE_CREDENTIAL:-}}")


def test_a_part_meets_only_whom_it_calls(release, home):
    agent = _agent(home, platforms=["signal", "discord", "whatsapp", "instagram"])
    on = {name: set(one["networks"]) for name, one in _render(release, agent)["services"].items()}
    assert on["portal"] == {"portal"}
    assert on["portal-relay"] == {"portal", "portal-front"}
    assert on["kratos"] == {"ory", "db-ory"} and on["hydra"] == {"ory-issuer", "db-ory"}
    for platform in agent.platforms:
        assert on[f"{platform}-bridge"] == {"nora", "db"}
    assert on["bridge-projection"] == {"nora", "db"}
    assert on["kratos-migrate"] == {"db-ory"}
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


def test_its_issuer_is_told_the_same_addresses_as_the_first_agents(release, home):
    made = _render(release, agent := _agent(home))["services"]["hydra"]["environment"]
    assert {name: value for name, value in made.items() if name.startswith((
        "URLS_", "WEBFINGER_"))} == Issuer(agent.address, agent.address).environment()


def test_an_agent_on_this_machine_alone_has_no_issuer(release, home):
    agent = _agent(home, address="http://localhost:3402")
    made = _render(release, agent)
    assert not {"hydra", "hydra-migrate", "portal-issuer"} & set(made["services"])
    assert "ory-issuer" not in made["networks"]


def test_its_sign_in_is_made_anew_when_a_release_brings_other_settings_for_it(release, home):
    changed = copy.deepcopy(release)
    changed["x-nora-ory"]["configs"]["ory-kratos"]["content"] += "# one setting more"
    told = [{name: one["labels"].get("io.nora.files")
             for name, one in _render(given, _agent(home))["services"].items()}
            for given in (release, changed)]
    assert {name for name in told[0] if told[0][name] != told[1][name]} == {"kratos"}


def test_every_line_span_and_count_says_whose_it_is_and_the_first_agent_says_nothing(release, home):
    made = _render(release, _agent(home, platforms=["whatsapp"]))["services"]
    assert {one["environment"]["OTEL_RESOURCE_ATTRIBUTES"] for one in made.values()} == {
        "service.namespace=tim"}
    assert "OTEL_RESOURCE_ATTRIBUTES" not in json.dumps(release)


def test_a_release_with_keto_gives_it_one_and_a_release_without_it_nothing_of_it(release, home):
    agent = _agent(home, platforms=["signal"])
    without = json.dumps(_render(release, agent)).replace(str(home.root), "")
    assert "keto" not in without.lower()
    services = _render(give_keto(copy.deepcopy(release)), agent)["services"]
    assert services["keto"]["container_name"] == "nora-tim-keto"
    assert services["keto-migrate"]["profiles"] == ["once"]
    assert services["keto"]["networks"] == {
        "ory": {"aliases": ["keto-write"]}, "keto-read": {}, "db-ory": {}}
    assert set(services["bridge-projection"]["networks"]) == {"nora", "keto-read", "db"}


# --- its files ---


@pytest.mark.parametrize("earlier", [True, False])
def test_only_a_release_with_keto_has_secrets_logins_and_settings_made_for_it(
    home, monkeypatch, earlier,
):
    agent = _agent(home)
    monkeypatch.setattr(files, "in_image",
                        lambda *_, **__: json.dumps({"pairs": [], "media": "generated"}))
    monkeypatch.setattr(files, "server", lambda _project, _service: None)
    kept = files.make_secrets(agent, "image", earlier=earlier)
    logins = files.login_passwords(kept, agent, earlier=earlier)
    settings = files.settings(agent, "A" * 43 + "=", "Tim", earlier=earlier)
    assert {name for name in kept if "KETO" in name} == (
        {"ORY_KETO_DB_PASSWORD", "ORY_KETO_DSN"} if earlier else set())
    assert set(logins) == {"nora_tim_owner", "nora_tim_access", "nora_tim_kratos",
                           "nora_tim_hydra", *(["nora_tim_keto"] if earlier else [])}
    assert ("keto_write_url" in settings) is earlier
    # Its files say the same after a release without it, and serve the way back.
    assert files.make_secrets(agent, "image", earlier=False) == kept


def _settings(agent: Agent, monkeypatch: pytest.MonkeyPatch, *, helpers: bool = True) -> str:
    monkeypatch.setattr(files, "server", lambda _project, _service: "it runs" if helpers else None)
    return files.settings(agent, "A" * 43 + "=", "Tim", earlier=False)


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


def _host(home: Installation) -> None:
    (home.root / "config.toml").write_text(
        '[api.public]\nenabled = true\nportal_origin = "https://first.example"\n# mine\n')
    for name, wanted in (("tim", "up"), ("bob", "stopped")):
        agent = _agent(home, name, step="up", wanted=wanted)
        agent.save()
        (agent.folder / "config.toml").write_text(f'[agent]\nname = "{name}"\n')
        (agent.folder / "seed.md").write_text(f'---\nname: {name} "the" 🐉 陳\n---\n')


def _told(home: Installation, own: str) -> list[tuple[str, str, str]]:
    """As a public door reads the file."""
    return [(one.id, one.name, one.url)
            for one in _others(home.neighbours / "agents.json", own)]


def test_each_agent_is_told_the_others_that_run_and_only_their_names_and_addresses(home):
    _host(home)
    before = {path: path.read_text() for path in home.root.rglob("config.toml")}
    neighbours.tell_all(home)
    tim = ("tim", 'tim "the" 🐉 陳', "https://tim.example")
    first = ("nora", "Nora", "https://first.example")
    assert _told(home, "https://first.example") == [tim]
    assert _told(home, "https://tim.example") == [first]
    gone = home.agent("tim")
    gone.wanted = "stopped"
    gone.save()
    neighbours.tell_all(home)
    assert _told(home, "https://first.example") == []
    assert {path: path.read_text() for path in home.root.rglob("config.toml")} == before


def test_the_doors_read_the_file_though_the_folder_above_is_the_operators_alone(home):
    _host(home)
    neighbours.tell_all(home)
    there = home.neighbours
    assert there.stat().st_mode & 0o777 == 0o755
    assert (there / "agents.json").stat().st_mode & 0o777 == 0o644


def test_a_link_in_the_place_of_that_folder_opens_nothing_else_to_everybody(home, tmp_path):
    _host(home)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    home.neighbours.parent.mkdir(exist_ok=True)
    home.neighbours.symlink_to(private)
    with pytest.raises(RefusedError, match="not a folder of its own"):
        neighbours.tell_all(home)
    assert private.stat().st_mode & 0o777 == 0o700
    assert list(private.iterdir()) == []


@pytest.mark.parametrize(("answer", "taken"), [
    ("1", True), ("FATAL:  permission denied for database", False),
    ("FATAL:  password authentication failed for user", False), ("could not connect", None)])
def test_a_login_is_tried_once_and_its_one_answer_decides(home, monkeypatch, answer, taken):
    asked: list[str] = []
    monkeypatch.setattr(postgres_module, "docker",
                        lambda *_, step, **__: asked.append(step) or answer)
    postgres = object.__new__(postgres_module.Postgres)
    postgres.container = "db"
    if taken is None:
        with pytest.raises(StepError):
            postgres.takes("nora_main", "word", "nora")
    else:
        assert postgres.takes("nora_main", "word", "nora") is taken
    assert asked == ["try a login"]


@DOCKER_CLI
def test_an_added_agents_door_has_the_file_and_nobody_else(release, home):
    services = _render(release, _agent(home))["services"]
    mount = f"{home.root}/instances/.neighbours:{TOLD}:ro"
    assert [name for name, one in services.items() if mount in one.get("volumes", [])] == [
        "public-door"]


@pytest.mark.parametrize("name", ["", " ", "x" * 65, "a\tb", "a\x7fb"])
def test_a_name_that_nobody_can_be_called_never_reaches_the_others(home, name):
    _host(home)
    with pytest.raises(RefusedError):
        files.check_called(name)
    # The operator wrote it into the seed later: the others are told the name it has at the host.
    (home.folder("tim") / "seed.md").write_text(f"---\nname: {name}\n---\n")
    neighbours.tell_all(home)
    assert _told(home, "https://first.example") == [("tim", "tim", "https://tim.example")]


def test_every_secret_and_setting_is_read_back_before_it_stands(home, monkeypatch, tmp_path):
    agent = _agent(home)
    files.keep_secrets(agent, A='one "two" 🐉')
    assert files.secrets_of(agent) == {"A": 'one "two" 🐉'}
    monkeypatch.setattr(files, "in_toml", lambda text: '"other"')
    with pytest.raises(ValueError, match="stays as it is"):
        files.keep_secrets(agent, A="two")
    assert files.secrets_of(agent) == {"A": 'one "two" 🐉'}


def test_the_first_agents_lines_go_into_its_file_once_and_leave_the_rest(home):
    path = home.root / ".env"
    path.write_text("A=1\nB='two words'\n")
    path.chmod(0o640)
    prepare._write_lines(home, {"NORA_MAIN_DATABASE_URL": "x"})
    path.write_text(path.read_text() + "C=3\n")
    prepare._write_lines(home, {"NORA_MAIN_DATABASE_URL": "y"})
    prepare._write_lines(home, {"NORA_FILES_USER": "z=1"})
    text = path.read_text()
    assert text.startswith("A=1\nB='two words'\n") and text.endswith("\nC=3\n")
    assert "NORA_FILES_USER=z=1\nNORA_MAIN_DATABASE_URL=y\n" in text
    assert text.count("NORA_MAIN_DATABASE_URL") == 1 and path.stat().st_mode & 0o777 == 0o640
    written = path.stat().st_ino
    prepare._write_lines(home, {"NORA_FILES_USER": "z=1"})
    assert path.stat().st_ino == written


def test_what_root_writes_is_the_operators_and_follows_no_link(tmp_path, monkeypatch):
    given = []
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr("os.chown", lambda path, uid, gid, *, follow_symlinks: given.append(
        (path.name, uid, gid, follow_symlinks)))
    monkeypatch.setattr("os.fchown", lambda _file, uid, gid: given.append((uid, gid)))
    write_private(tmp_path / "failed" / "start.log", "words")
    mine = tmp_path.stat()
    assert given == [("failed", mine.st_uid, mine.st_gid, False), (mine.st_uid, mine.st_gid)]
    assert (tmp_path / "failed" / "start.log").stat().st_mode & 0o777 == 0o600
    # Whoever may write in the folder laid a link at every name that could be guessed.
    victim = tmp_path / "victim"
    victim.write_text("as it was")
    for name in ("start.log", ".start.log.new", ".start.log.tmp"):
        (tmp_path / "failed" / name).unlink(missing_ok=True)
        (tmp_path / "failed" / name).symlink_to(victim)
    write_private(tmp_path / "failed" / "start.log", "other words")
    assert victim.read_text() == "as it was"
    assert (tmp_path / "failed" / "start.log").read_text() == "other words"


def test_a_file_that_the_check_refuses_never_takes_the_place(tmp_path):
    path = tmp_path / "kept"
    write_private(path, "old")

    def refuses(tried: Path) -> None:
        assert tried.read_text() == "new"
        raise StepError("no")
    with pytest.raises(StepError):
        write_private(path, "new", check=refuses)
    assert path.read_text() == "old" and [one.name for one in tmp_path.iterdir()] == ["kept"]


@pytest.mark.parametrize("address", [
    "http://tim.example", "https://tim.example/x", "https://", "https://u:p@tim.example",
    "https://first.example:8443", "https://bob.example", "tim.example"])
def test_an_address_is_a_host_name_that_no_other_agent_has(home, address):
    _host(home)
    with pytest.raises(RefusedError):
        cli.check_address(home, "tim", address)
    assert cli.check_address(home, "tim", "https://Tim.example/") == "https://tim.example"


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
    asked, real = [], io.open

    def opened(file, mode="r", *rest, **more):
        if str(file) == str(lock):
            asked.append(mode)
        return real(file, mode, *rest, **more)

    monkeypatch.setattr("io.open", opened)
    home = cli.installation(None, None, None)
    with cli.held(home), pytest.raises(RefusedError, match="a deployment"), cli.held(home):
        pass
    assert asked == ["r", "r"]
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


def test_the_object_store_is_asked_without_waiting_for_the_end_of_an_input(
    home: Installation, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A `docker exec -i` whose end nobody told: once it kept a removal waiting without end."""
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nfor word; do case "$word" in\n  @-) cat;; @*) cat "${word#@}";;\n'
                    "esac; done\nprintf 200\n")
    curl.chmod(0o700)
    never, kept_open = os.pipe()

    def docker(*words: str, env: dict[str, str], **_: Any) -> str:
        return subprocess.run(  # noqa: S603
            words[words.index("store") + 1:], check=True, capture_output=True, text=True,
            timeout=10, env={**env, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
            stdin=never if "-i" in words else subprocess.DEVNULL).stdout

    monkeypatch.setattr(objects, "server", lambda *_: "store")
    monkeypatch.setattr(objects, "docker", docker)
    store = objects.Objects(home)
    try:
        assert store._ask("DELETE", "/gone") == "200"
        assert store._ask("PUT", "/kept", '{"a": "$b `c` \\\\"}') == '{"a": "$b `c` \\\\"}\n200'
    finally:
        os.close(never)
        os.close(kept_open)
