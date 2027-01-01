"""The web app in a release: its image is always published, and the installed wrapper runs the
public door, the file server and its relay only while `[api.public]` is enabled."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from scripts import komodo_deploy, release_bundle, secret_delivery
from tests.unit.earlier_release import KETO_SECRETS
from tests.unit.release_manifests import as_before_the_groups
from tests.unit.test_installed_ory import (
    DOCKER_CLI,
    ISSUER_SECRETS,
    ORY_SECRETS,
    git,
    today_env,
)

ROOT = Path(__file__).resolve().parents[2]
PORTAL = {"public-door", "portal", "portal-relay"}
PROJECT = "portal-release"
ORIGIN = "https://portal.example"
ON = f"""[identity]
backend = "managed"
[api.public]
enabled = true
portal_origin = "{ORIGIN}"
"""
MODEL_KEY = "GENERATED_MODEL_KEY"


def _source() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def _release() -> tuple[dict[str, Any], dict[str, Any]]:
    images = {name: f"{release_bundle.REGISTRY}{name}@sha256:" + f"{number:x}" * 64
              for number, name in enumerate(release_bundle.BUILDS)}
    tree, manifest = release_bundle.render(_source(), images, "v8.1.0", "b" * 40)
    manifest["artifacts"] = {name: {"image": image} for name, image in images.items()}
    return tree, manifest


class Host:
    """A host with the wrapper installed: Compose reads the files for real, and every command that
    would change something is recorded and answered as Docker answers it."""

    def __init__(self, directory: Path, monkeypatch: pytest.MonkeyPatch,
                 wrapper: ModuleType = komodo_deploy) -> None:
        self.wrapper = wrapper
        self.runtime, self.control = directory / "runtime", directory / "control"
        self.runtime.mkdir()
        self.control.mkdir()
        self.tree, self.manifest = _release()
        self.calls: list[tuple[str, list[str]]] = []
        self.models: list[dict[str, Any]] = []
        self.answers: dict[str, str] = {}
        self.given: dict[str, dict[str, str] | None] = {}
        self.unwell: dict[str, Any] = {}
        self.unstarted: list[str] = []
        self.refuses_to_remove = False
        self._run = wrapper.run
        shutil.copy(ROOT / "scripts/verify-deploy.py", self.control)
        monkeypatch.setattr(wrapper, "__file__", str(self.control / "komodo_deploy.py"))
        monkeypatch.setattr(wrapper, "run", self.run)
        monkeypatch.setattr(time, "sleep", lambda _seconds: None)
        self.credentials = {
            **today_env((ROOT / "docker-compose.yml").read_text(), self.runtime), **ORY_SECRETS,
            **ISSUER_SECRETS, "NORA_ACCESS_READER_DB_PASSWORD": "generated-reader",
            MODEL_KEY: "generated-model-key", "GENERATED_FILES_KEY": "generated$files"}

    def configure(self, text: str) -> None:
        (self.runtime / "config.toml").write_text(text)
        (self.runtime / "secret.toml").write_text("[credentials]\n" + "".join(
            f"{name} = {json.dumps(value)}\n" for name, value in self.credentials.items()))

    def deploy(self) -> dict[str, Any]:
        """Apply the release and answer the Compose model its services were started from."""
        path = self.control / "compose.json"
        path.write_text(json.dumps(self.tree))
        self.calls.clear()
        self.models.clear()
        self.wrapper.apply_release(["docker", "compose", "-p", PROJECT, "-f", str(path)],
                                   self.manifest, self.runtime, PROJECT)
        return self.models[-1]

    def stage(self, name: str) -> list[list[str]]:
        return [command for stage, command in self.calls if stage == name]

    def run(self, command: list[str], *, stage: str, output: bool = False,
            env: dict[str, str] | None = None) -> str:
        self.calls.append((stage, command))
        self.given[stage] = env
        if "config" in command and command[:2] == ["docker", "compose"]:
            text = self._run(command, stage=stage, output=True)
            if stage == "final-compose-config":
                self.models.append(json.loads(text))
            return text
        if stage == "stamp-readback":
            return json.dumps(self.manifest)
        if stage == "readback":
            return self._read_back(command)
        return self.answers.get(stage, "")

    def _read_back(self, command: list[str]) -> str:
        if command[1] == "image":
            return command[3]
        started = [name for name in self.models[-1]["services"]
                   if any(name in up for up in self.stage("recreate"))]
        if "status=created" in command:
            return "\n".join(self.unstarted)
        if command[1] == "ps":
            return "\n".join(started)
        if command[1] == "rm":
            if self.refuses_to_remove:
                raise self.wrapper.CommandError("readback", 1, None)
            return ""
        return json.dumps([{
            "Id": name, "Image": self.models[-1]["services"][name.split("_")[-1]]["image"],
            "RestartCount": self.unwell.get(name, 0), "State": {"Running": True},
            "Config": {"Labels": {"com.docker.compose.project": PROJECT,
                                  "com.docker.compose.service": name.split("_")[-1]}},
        } for name in command[3:]])


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    return Host(tmp_path, monkeypatch)


def test_a_release_publishes_the_portals_image_and_asks_no_host_to_run_it():
    tree, manifest = _release()
    assert "portal" in release_bundle.BUILDS and "portal" not in release_bundle.REUSE_RECIPES
    assert not PORTAL & (set(tree["services"]) | set(manifest["services"]))
    services = tree["x-nora-portal"]["services"]
    assert services["portal"]["image"] == manifest["artifacts"]["portal"]["image"]
    assert services["public-door"]["image"] == manifest["services"]["nora"]
    assert not any("build" in service for service in services.values())
    assert all(mount.startswith("${NORA_RUNTIME_ROOT:?}/")
               for mount in services["public-door"]["volumes"])
    release_bundle.validate_manifest({k: v for k, v in manifest.items() if k != "artifacts"})


@pytest.mark.parametrize("fault", ["missing", "mutable"])
def test_a_release_without_the_portals_pinned_image_is_refused(fault: str):
    images = {name: f"{release_bundle.REGISTRY}{name}@sha256:" + "a" * 64
              for name in release_bundle.BUILDS}
    if fault == "missing":
        del images["portal"]
    else:
        images["portal"] = f"{release_bundle.REGISTRY}portal:latest"
    with pytest.raises(ValueError):
        release_bundle.render(_source(), images, "v8.1.0", "b" * 40)


@DOCKER_CLI
def test_switched_off_a_deployment_is_what_it_was_without_the_portal(host: Host):
    host.configure("[api.public]\nenabled = false\n")
    with_portal, calls = host.deploy(), list(host.calls)
    del host.tree["x-nora-portal"]
    without = host.deploy()
    assert with_portal.pop("x-nora-portal")
    assert json.dumps(with_portal) == json.dumps(without)

    def changed(commands: list[tuple[str, list[str]]]) -> list[tuple[str, list[str]]]:
        return [(stage, command) for stage, command in commands if stage in ("pull", "recreate")]

    assert changed(calls) == changed(host.calls) != []
    assert not PORTAL & {word for _, command in calls for word in command}


@DOCKER_CLI
@pytest.mark.parametrize("ory", [False, True])
def test_switched_on_it_adds_the_door_the_file_server_and_its_relay(host: Host, ory: bool):
    managed = f"[identity.managed]\ndeploy_ory = {str(ory).lower()}\n"
    host.answers = {"ory-network": "generated_ory", "ory-find-db": "database",
                    "ory-db-endpoint": '{"generated_ory": {"Aliases": ["db"]}}'} if ory else {}
    host.configure(ON.replace("true", "false") + managed)
    without = host.deploy()
    host.configure(ON + managed)
    model = host.deploy()
    assert set(model["services"]) - set(without["services"]) == PORTAL
    assert set(model["networks"]) - set(without["networks"]) == {"portal", "portal-front"}
    for stage in ("pull", "recreate"):
        [command] = host.stage(stage)
        assert set(command) >= PORTAL
    kratos = model["services"].get("kratos")
    added = {} if kratos is None else {
        name: kratos["environment"].pop(name)
        for name in set(kratos["environment"]) - set(without["services"]["kratos"]["environment"])}
    assert added == (komodo_deploy.passkey_settings(ORIGIN) if ory else {})
    # Nothing else of the installation moved.
    assert {name: service for name, service in model["services"].items()
            if name not in PORTAL} == without["services"]
    joined = {name: set(service["networks"]) for name, service in model["services"].items()}
    assert joined["public-door"] == {"nora", "embedder", "face-recogniser", "portal"} | (
        {"ory"} if ory else set())


@DOCKER_CLI
def test_where_the_host_says_how_the_door_logs_the_release_does_not(host: Host):
    """`compose.d` can send a log to a store. The file server beside it keeps the release's own."""
    journal = {"driver": "journald", "options": {"tag": "public-door"}}
    host.tree["services"]["public-door"] = {"logging": journal}
    host.configure(ON)
    services = host.deploy()["services"]
    assert services["public-door"]["logging"] == journal
    assert services["portal"]["logging"]["driver"] == "json-file"
    # Options alone are no choice of a log: the release's driver and its limits stay.
    del journal["driver"]
    kept = host.deploy()["services"]["public-door"]["logging"]
    assert kept["driver"] == "json-file" and kept["options"]["max-size"] == "10m"


WITH_ISSUER = f"""{ON}url = "{ORIGIN}"
[identity.managed]
deploy_ory = true
hydra_admin_url = "http://hydra:4445"
"""
INSTALLED = {
    f"{part}-{stage}": answer for part, network in (("ory", "ory"), ("issuer", "ory-issuer"))
    for stage, answer in (("network", f"generated_{network}"), ("find-db", "database"), (
        "db-endpoint", json.dumps({f"generated_{network}": {"Aliases": ["db"]}})))}


@DOCKER_CLI
def test_with_an_issuer_the_door_reaches_it_and_the_file_server_a_relay_to_its_public_side(
    host: Host,
):
    host.answers = INSTALLED
    host.configure(WITH_ISSUER)
    model = host.deploy()
    services = model["services"]
    joined = {name: set(service.get("networks") or {}) for name, service in services.items()}
    # Whoever reaches its admin port can answer the issuer for anybody.
    assert {name for name, networks in joined.items() if "ory-issuer" in networks} == {
        *komodo_deploy.ISSUER_SERVICES, "db", "nora", "public-door", "portal-issuer"}
    assert joined["portal-issuer"] == {"portal", "ory-issuer"}
    assert joined["portal"] == {"portal"}
    assert {name: value for name, value in services["portal"]["environment"].items()
            if "ISSUER" in name} == {"NORA_ISSUER_ROUTES": "/etc/caddy/issuer.caddy"}
    assert not services["portal-issuer"].get("environment")
    for stage in ("pull", "recreate"):
        [command] = host.stage(stage)
        assert "portal-issuer" in command
    order = [stage for stage, _ in host.calls]
    assert order.index("issuer-ready") < order.index("recreate")


@DOCKER_CLI
def test_an_issuer_on_a_host_of_its_own_is_the_same_but_for_what_the_file_server_and_it_are_told(
    host: Host,
):
    host.answers = INSTALLED
    host.configure(WITH_ISSUER)
    beside = host.deploy()["services"]
    host.configure(WITH_ISSUER.replace(
        "[identity.managed]", 'issuer_url = "https://auth.example"\n[identity.managed]'))
    apart = host.deploy()["services"]
    assert {name: value for name, value in apart["portal"]["environment"].items()
            if "ISSUER" in name} == {"NORA_ISSUER_ROUTES": "/etc/caddy/issuer-host.caddy",
                                     "NORA_ISSUER_HOST": "auth.example"}
    told = apart["hydra"]["environment"]
    assert told["URLS_SELF_ISSUER"] == "https://auth.example"
    # People stay with the portal's pages, and clients register where the issuer is.
    assert told["URLS_DEVICE_VERIFICATION"] == f"{ORIGIN}/sign-in/issuer/code"
    assert (told["WEBFINGER_OIDC_DISCOVERY_CLIENT_REGISTRATION_URL"]
            == "https://auth.example/oauth2/register")
    for name in ("portal", "hydra"):
        del beside[name]["environment"], apart[name]["environment"]
    assert apart == beside


@DOCKER_CLI
def test_a_release_whose_file_server_has_no_way_to_a_separate_issuer_is_refused_before_a_pull(
    host: Host,
):
    # Such a one came before, and a rollback deploys it again.
    host.answers = INSTALLED
    del host.tree["x-nora-issuer-host"]
    host.configure(WITH_ISSUER)
    assert host.deploy()["services"]["portal"]["environment"]["NORA_ISSUER_ROUTES"]
    host.configure(WITH_ISSUER.replace(
        "[identity.managed]", 'issuer_url = "https://auth.example"\n[identity.managed]'))
    with pytest.raises(ValueError, match="cannot serve the issuer on a host of its own"):
        host.deploy()
    assert not host.stage("pull") and not host.stage("recreate")


@pytest.mark.parametrize("url", [ORIGIN, f"{ORIGIN}/"])
def test_clients_register_below_the_issuers_address_however_that_ends(url: str):
    issuer = komodo_deploy.installed_issuer({
        "identity": {"managed": {"hydra_admin_url": "http://hydra:4445"}},
        "api": {"public": {"url": url, "portal_origin": ORIGIN}}})
    assert issuer is not None
    told = issuer.environment()
    assert (told["URLS_SELF_ISSUER"], told["WEBFINGER_OIDC_DISCOVERY_CLIENT_REGISTRATION_URL"]
            ) == (url, f"{ORIGIN}/oauth2/register")


@pytest.mark.parametrize("public", [
    'issuer_url = "http://auth.example"', 'issuer_url = "https://auth.example/issuer"',
    'issuer_url = "https://portal.example:8443"', 'issuer_url = "https://a.example,b.example"'])
def test_an_issuer_that_is_no_https_host_of_its_own_stops_the_release_before_anything_changes(
    host: Host, public: str,
):
    host.configure(WITH_ISSUER.replace("[identity.managed]", f"{public}\n[identity.managed]"))
    with pytest.raises(ValueError, match=r"the issuer needs|a host of its own"):
        host.deploy()
    assert not host.calls


@DOCKER_CLI
def test_an_issuer_removed_from_beside_the_web_app_leaves_nothing_of_the_release_on_its_network(
    host: Host,
):
    host.configure(ON)
    host.answers = {"issuer-find-containers": "hydra\nrelay", "issuer-network": "generated_issuer",
                    "issuer-find-endpoint": "attached"}
    model = host.deploy()
    assert "portal-issuer" not in model["services"]
    assert "NORA_ISSUER_ROUTES" not in model["services"]["portal"]["environment"]
    # The relay goes by its label with the issuer's own containers, and the door is taken off.
    assert host.tree["x-nora-portal-issuer"]["services"]["portal-issuer"]["labels"] == {
        "io.nora.release.portal": "true", "io.nora.release.issuer": "true"}
    assert {word.rpartition("=")[2] for command in host.stage("issuer-find-endpoint")
            for word in command if "compose.service=" in word} == {"db", "nora", "public-door"}
    order = [stage for stage, _ in host.calls]
    assert (order.index("issuer-remove-containers") < order.index("issuer-detach")
            < order.index("issuer-remove-network") < order.index("recreate"))


@DOCKER_CLI
def test_the_file_server_reaches_the_door_and_nothing_else(host: Host):
    host.configure(ON)
    model = host.deploy()
    services, networks = model["services"], model["networks"]
    assert {name for name, service in services.items()
            if "portal" in service.get("networks", {})} == PORTAL
    assert set(services["portal"]["networks"]) == {"portal"}
    assert set(services["portal-relay"]["networks"]) == {"portal", "portal-front"}
    assert networks["portal"]["internal"] is True
    assert networks["portal"]["driver_opts"] == {
        "com.docker.network.bridge.gateway_mode_ipv4": "isolated"}
    assert "ports" not in services["portal"] and "ports" not in services["public-door"]
    [port] = services["portal-relay"]["ports"]
    assert (port["host_ip"], port["published"]) == ("127.0.0.1", "3401")
    host.credentials["NORA_PORTAL_PORT"] = "4500"
    host.configure(ON)
    [port] = host.deploy()["services"]["portal-relay"]["ports"]
    assert (port["host_ip"], port["published"]) == ("127.0.0.1", "4500")


@DOCKER_CLI
def test_the_door_gets_the_credentials_it_reads_and_no_other(host: Host):
    host.configure(f'''{ON}[llm]
api_key_env = "{MODEL_KEY}"
[media.rustfs]
secret_key_env = "GENERATED_FILES_KEY"
[media.describe.video]
api_key_env = "{MODEL_KEY}"
''')
    services = host.deploy()["services"]
    assert services["nora"]["environment"][MODEL_KEY] == "generated-model-key"
    door = services["public-door"]["environment"]
    assert door["GENERATED_FILES_KEY"].replace("$$", "$") == "generated$files"
    assert set(door) == {
        "DATABASE_URL", "RUSTFS_ROOT_USER", "RUSTFS_ROOT_PASSWORD", "GENERATED_FILES_KEY",
        "MEDIA_ENCRYPTION_KEY", "NORA_OTP_SECRET", "AUTH_TELEGRAM_ID", "AUTH_TELEGRAM_SECRET",
        "NORA_PRESENCE_DIRECTORY_KEY", "SENTRY_DSN", "LANGFUSE_OTLP_HEADERS", "TZ"}
    for name in ("portal", "portal-relay"):
        assert set(services[name].get("environment") or {}) <= {"NORA_PUBLIC_DOOR"}


@DOCKER_CLI
def test_a_door_that_does_not_stay_up_blocks_the_release_like_any_service(host: Host):
    host.configure(ON)
    host.unwell["public-door"] = 1
    with pytest.raises(RuntimeError, match="public-door: not healthy"):
        host.deploy()
    assert not (host.control / "release-deploy.json").exists()
    with pytest.raises(RuntimeError, match="blocked"):
        host.deploy()
    (host.control / "release-attempt.json").unlink()
    host.unwell.clear()
    host.deploy()
    assert (host.control / "release-deploy.json").exists()


@DOCKER_CLI
def test_settings_the_door_refuses_stop_the_release_before_anything_changes(
    host: Host, monkeypatch: pytest.MonkeyPatch,
):
    host.configure(ON)

    def run(command: list[str], *, stage: str, output: bool = False) -> str:
        if stage == "public-door-validation":
            assert "public_door_process" in command[-1]
            raise komodo_deploy.CommandError(stage, 1, None)
        return host.run(command, stage=stage, output=output)

    monkeypatch.setattr(komodo_deploy, "run", run)
    with pytest.raises(komodo_deploy.CommandError, match="public-door-validation"):
        host.deploy()
    assert not host.stage("recreate") and not (host.control / "release-attempt.json").exists()


@DOCKER_CLI
def test_switching_it_off_removes_what_the_release_started_before_ory_loses_its_network(
    host: Host,
):
    host.configure("[api.public]\nenabled = false\n")
    host.answers = {"portal-find-containers": "door\nserver\nrelay",
                    "portal-find-networks": "inside\nfront", "ory-network": "generated_ory"}
    host.deploy()
    label = "label=io.nora.release.portal=true"
    assert all(label in command and f"label=com.docker.compose.project={PROJECT}" in command
               for stage in ("portal-find-containers", "portal-find-networks")
               for command in host.stage(stage))
    order = [stage for stage, _ in host.calls]
    assert host.stage("portal-remove-containers") == [
        ["docker", "rm", "-f", "door", "server", "relay"]]
    assert host.stage("portal-remove-networks") == [
        ["docker", "network", "rm", "inside", "front"]]
    assert (order.index("portal-remove-containers") < order.index("portal-remove-networks")
            < order.index("ory-remove-network") < order.index("recreate"))
    tree = host.tree["x-nora-portal"]
    assert all(part["labels"] == {"io.nora.release.portal": "true"}
               for part in (*tree["services"].values(), *tree["networks"].values()))


@DOCKER_CLI
def test_an_older_release_without_the_web_app_still_deploys_and_removes_it(
    host: Host, capsys: pytest.CaptureFixture[str],
):
    host.configure(ON)
    del host.tree["x-nora-portal"]
    host.answers = {"portal-find-containers": "door"}
    model = host.deploy()
    assert not PORTAL & set(model["services"])
    assert host.stage("portal-remove-containers") and host.stage("recreate")
    assert "carries no web app" in capsys.readouterr().out


@pytest.mark.parametrize("value", ['"true"', "1"])
def test_the_switch_is_a_strict_boolean(host: Host, value: str):
    host.configure(f"[api.public]\nenabled = {value}\n")
    with pytest.raises(ValueError, match="enabled requires a TOML boolean"):
        host.deploy()
    assert not host.calls


def test_the_doors_credentials_are_named_from_the_settings_it_reads():
    config = {"store": {"database_url_env": "A"}, "obs": {"errors": {"dsn_env": "B"}},
              "otp": {"secret_env": "C", "api_token_env": "NOT_OTP_BEARER"},
              "presence": {"directory_key_env": "D", "password_env": "NOT_PRESENCE"},
              "identity": {"managed": {"kratos_admin_key_env": "E"},
                           "authentication": {"portal": {"key_env": "NOT_OLD_PORTAL"}}},
              "media": {"encryption_key_env": "G", "rustfs": {"access_key_env": "F"}},
              "bridges": {"token_env": "NOT_BRIDGE"}}
    names = [*"ABCDEFG", "NOT_OTP_BEARER", "NOT_PRESENCE", "NOT_OLD_PORTAL", "NOT_BRIDGE"]
    given = secret_delivery.public_door_credentials(config, dict.fromkeys(names, "generated"))
    assert set(given) == set("ABCDEFG")


def test_the_presence_service_is_given_the_key_it_asks_for_under_any_name():
    config = {"presence": {"directory_key_env": "RENAMED", "password_env": "LOGIN",
                           "refresh_url": "http://generated.invalid"}}
    assert secret_delivery.service_references(config)["presence"] == {"RENAMED", "LOGIN"}


# Wrappers from before the old web app left: the first and the last that know the web app and no
# issuer. A host keeps the one it has until somebody replaces it by hand.
OLDER_WRAPPERS = {"older-wrapper": "1a2bfaaf9c5886f987061ed964cfaaf80b9c2580",
                  "last-wrapper": "84df90cc72f3fc86ca86398719847a257d58b601"}
ISSUER_SECTIONS = ("x-nora-issuer", "x-nora-portal-issuer")


def _older_wrapper(
    revision: str, directory: Path, monkeypatch: pytest.MonkeyPatch,
) -> ModuleType:
    """The wrapper of that revision with the credentials file installed beside it."""
    loaded = {}
    for name in ("secret_delivery", "komodo_deploy"):
        path = directory / f"{name}.py"
        path.write_text(git("show", f"{revision}:scripts/{name}.py"))
        spec = importlib.util.spec_from_file_location(f"older_{name}", path)
        assert spec is not None and spec.loader is not None
        loaded[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded[name])
    monkeypatch.setitem(sys.modules, "secret_delivery", loaded["secret_delivery"])
    return loaded["komodo_deploy"]


@pytest.mark.parametrize("older", OLDER_WRAPPERS.values(), ids=OLDER_WRAPPERS)
def test_a_wrapper_that_still_wants_the_old_web_app_refuses_before_it_does_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older: str,
):
    host = Host(tmp_path, monkeypatch, _older_wrapper(older, tmp_path, monkeypatch))
    host.configure(ON)
    with pytest.raises(ValueError, match="service set"):
        host.deploy()
    assert host.calls == []
    assert not (host.control / "release-attempt.json").exists()  # so it can be tried again


@DOCKER_CLI
def test_a_wrapper_that_still_wants_keto_refuses_before_it_replaces_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    """v8.0.107's, on a host that has not replaced it: Compose knows no such service."""
    wrapper = _older_wrapper("552f0cee4fcaefb402792903eb651f8135ee416c", tmp_path, monkeypatch)
    host = Host(tmp_path, monkeypatch, wrapper)
    host.tree, host.manifest["services"] = as_before_the_groups(  # the names it knows
        host.tree, host.manifest["services"]["nora"])
    host.credentials |= KETO_SECRETS
    host.configure("[identity.managed]\ndeploy_ory = true\n")

    def run(command: list[str], *, stage: str, **more: Any) -> str:
        if stage == "pull":  # for real, but for what would be fetched
            at = command.index("pull") + 1
            gone = [name for name in command[at:] if name in ("keto", "keto-migrate")]
            return host._run([*command[:at], *gone], stage=stage)
        return host.run(command, stage=stage, **more)

    monkeypatch.setattr(wrapper, "run", run)
    with pytest.raises(wrapper.CommandError, match="pull"):
        host.deploy()
    [said] = host.control.glob("failure-*.log")
    assert "no such service: keto" in said.read_text()
    assert host.calls and all("config" in command for _, command in host.calls)
    assert not (host.control / "release-attempt.json").exists()  # so it can be tried again


@DOCKER_CLI
@pytest.mark.parametrize("web", [False, True], ids=["no-web", "web"])
@pytest.mark.parametrize("ory", [False, True], ids=["no-ory", "ory"])
@pytest.mark.parametrize("issuer", [False, True], ids=["no-issuer", "issuer"])
def test_a_release_adds_no_issuer_unasked(host: Host, issuer: bool, ory: bool, web: bool):
    host.answers = INSTALLED if ory else {}
    if not issuer:  # then nobody has given it any credentials either
        host.credentials = {k: v for k, v in host.credentials.items() if k not in ISSUER_SECRETS}
    admin = 'hydra_admin_url = "http://hydra:4445"\n' if issuer else ""
    host.configure(f'''{ON.replace("true", str(web).lower())}url = "{ORIGIN}"
[identity.managed]
deploy_ory = {str(ory).lower()}
{admin}''')

    def installed() -> tuple[dict[str, Any], list[list[str]]]:
        model = host.deploy()
        return ({part: value for part, value in model.items() if not part.startswith("x-")},
                [command[command.index(stage):] for name, stage in (("pull", "pull"), (
                    "recreate", "up")) for command in host.stage(name)])

    released = installed()
    for section in ISSUER_SECTIONS:
        host.tree.pop(section, None)
    if issuer and ory:  # the one case in which an issuer is asked for and known
        host.configure((host.runtime / "config.toml").read_text().replace(admin, ""))
        added = set(released[0]["services"]) - set(installed()[0]["services"])
        assert added == {*komodo_deploy.ISSUER_SERVICES, *(["portal-issuer"] if web else [])}
    else:
        assert released == installed()
        assert "ory-issuer" not in released[0]["networks"]
        assert "portal-issuer" not in released[0]["services"]
