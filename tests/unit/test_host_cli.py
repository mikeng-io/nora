"""`nora init` and `nora doctor`: what is written on a stranger's computer is what Nora and Docker
Compose take, and says no secret."""

from __future__ import annotations

import inspect
import json
import re
import shlex
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import get_args

import pytest
import yaml

from nora.__main__ import build_parser
from nora.app import cli, set_up_cli
from nora.config import load
from nora.config.settings import SETTINGS
from nora.domain.api import SERVICE_CREDENTIAL_PREFIX, ContractName, ServiceRegistration
from nora.domain.connections import Standing
from nora.domain.resource_registry import unit_address
from nora.host_cli import credentials, doctor, lifecycle, main, settings
from nora.host_cli.docker import Compose, Ended, Host
from nora.host_cli.files import EnvFile, Instance, compose_template
from nora.host_cli.init import Present, Wishes, choose
from nora.host_cli.names import CAPABILITIES, PLATFORMS, HostError, Origin
from nora.infra.credentials.key_file import FileMasterKey, make_master_key
from nora.persons import load_persons
from nora.policy import load_policy
from nora.web.v1.door import validate_portal_origin
from nora.web.v1.services import Services
from scripts.komodo_deploy import Issuer
from tests.unit.test_installed_ory import DOCKER_CLI

ROOT = Path(__file__).resolve().parents[2]
#: What a stranger may ask for, with the services that run then.
COMBINATIONS = {
    "none": ((), set()),
    "discord": (("--platforms", "discord"), {"discord-bridge", "bridge-projection"}),
    "discord+portal": (("--platforms", "discord", "--portal"),
                       {"discord-bridge", "portal", "public-door", "kratos", "hydra"}),
    "telegram+portal": (("--platforms", "telegram", "--portal"),
                        {"telegram-bridge", "portal", "public-door", "kratos", "hydra"}),
    "whatsapp+portal": (("--platforms", "whatsapp", "--portal", "--origin", "https://nora.example"),
                        {"whatsapp-bridge", "portal", "public-door"}),
    "discord+voice+firecrawl": (
        ("--platforms", "discord", "--capabilities", "voice,firecrawl"),
        {"discord-bridge", "voice-wake", "stt", "firecrawl-api"}),
    "everything": (("--platforms", ",".join(PLATFORMS), "--capabilities", ",".join(CAPABILITIES),
                    "--portal"), {"signal-bridge", "instagram-bridge", "embedder", "rustfs"}),
}


class FakeHost(Host):
    """A computer with Docker as far as the commands ask it: which services run, one volume with a
    master key, and what she answers. A step that begins with one of `fails` does not work."""

    def __init__(self, *, programs=("docker",), engine="29.1.0", compose="2.40.0", volumes="none",
                 running=(), health=200, config_code=0, fails=(), key=False,
                 link=(0, "http://localhost:3401/set-up#generated", ""), restarting=False,
                 interrupted=(), parts=None) -> None:
        self.programs, self.engine, self.compose = programs, engine, compose
        self.volumes, self.running, self.health = volumes, set(running), health
        self.config_code, self.fails, self.key = config_code, fails, key
        self.link, self.restarting, self.interrupted = link, restarting, interrupted
        #: Her model, and how each connection stands, as the operator's `nora get` tells them.
        self.model, self.connections = ("generated/model", ()) if parts is None else parts
        self.did: list[str] = []
        self.waited = 0.0
        self.env: dict[str, str] = {}

    def has(self, program):
        return program in self.programs

    def wait(self, seconds):
        self.waited += seconds

    def status(self, url):
        if "nora" not in self.running:
            return None
        return self.health if url.endswith("/health") else 401

    def run(self, command, *, env=None, cwd=None, keep=False, into=None):
        assert self.has(command[0])
        if command[1] == "version":
            return Ended(0, self.engine) if self.engine else Ended(1, "", "no daemon")
        if command[1:3] == ["compose", "version"]:
            return Ended(0, self.compose) if self.compose else Ended(1, "", "no such command")
        if command[1:3] == ["volume", "inspect"]:
            return {"there": Ended(0), "none": Ended(1, "[]", "Error: get x: no such volume"),
                    "unknown": Ended(1, "[]", "failed to connect to the docker API")}[self.volumes]
        if command[1] == "inspect":
            return Ended(0, "ghcr.io/mikeng-io/nora-core:latest sha256:image")
        if command[1:3] == ["image", "inspect"]:
            return Ended(0, "ghcr.io/mikeng-io/nora-core@sha256:published")
        assert command[1:3] == ["compose", "--project-directory"]
        assert command[command.index("--env-file") + 1] == f"{command[3]}/.env"
        words = command[len(command) - command[::-1].index("-f") + 1:]
        self.env = dict(env)
        return self._compose(Path(command[3]), words, into)

    def _compose(self, folder, words, into):
        said = " ".join(words)
        if words[0] == "config":
            return Ended(self.config_code, "", "invalid" if self.config_code else "")
        if "ps" in words:
            if "--services" in words:
                return Ended(0, "\n".join(self.running))
            if words[1:] == ["--all", "-q"]:
                return Ended(0, "\n".join(self.running))
            there = self.restarting if words[1:3] == ["--status", "restarting"] else (
                "nora" in self.running or self.restarting)
            return Ended(0, "id" if there else "")
        self.did.append(said)
        if any(said.startswith(step) for step in self.interrupted):
            raise KeyboardInterrupt
        if any(said.startswith(step) for step in self.fails):
            return Ended(1, "", "it broke")
        if words[0] == "up":
            self.running |= {"db"} if words[-1] == "db" else self._chosen(folder)
        elif words[:2] == ["--profile", "*"] and words[2] == "down":
            self.running = set()
        elif words[:5] == ["--profile", "*", "rm", "--stop", "--force"]:
            self.running -= set(words[5:])
        elif words[0] == "exec" and "pg_dumpall" in words:
            into.write(b"-- everything she knows\n")
        elif words[:3] == ["exec", "-T", "signal-bridge"]:
            return Ended(0 if "signal-cli" in self.running else 7)
        elif words[-3:-1] == ["get", "settings"]:
            return Ended(0, json.dumps({"payload": {"items": [
                {"id": "llm.model", "value": self.model}]}}))
        elif words[-3:-1] == ["get", "connections"]:
            return Ended(0, json.dumps({"payload": {"items": [
                {"id": name.lower(), "name": name, "kind": kind, "state": state, "used": used,
                 "reason": None} for name, kind, state, used in self.connections]}}))
        elif words[0] == "exec":
            return Ended(*self.link)
        elif words[0] == "logs":
            return Ended(0, "startup failed: for a reason")
        elif words[-1] == settings.MASTER_KEY:
            if "auth" in words and self.key:
                return Ended(1, "", "it is there")
            self.key = True
            return Ended(0, "public_key generated-half=\n")
        return Ended(0)

    @staticmethod
    def _chosen(folder):
        profiles = set(EnvFile.read(folder / ".env").get("COMPOSE_PROFILES").split(","))
        return {name for name, one in yaml.safe_load(
            (folder / "compose.yaml").read_text())["services"].items()
            if "restart" in one and (not one.get("profiles") or profiles & set(one["profiles"]))}


def made(folder: Path, *words: str, host: Host | None = None) -> Instance:
    assert main(["init", "--non-interactive", "--dir", str(folder), "--timezone", "Europe/Paris",
                 *words], host or FakeHost()) == 0
    return Instance.of(str(folder), None)


@pytest.fixture(params=COMBINATIONS)
def combination(request, tmp_path):
    words, services = COMBINATIONS[request.param]
    return made(tmp_path / "nora", *words), services


def invoke(*words: str) -> int:
    return cli.run(build_parser().parse_args(words))


def test_nora_takes_the_settings_that_init_writes(combination, capsys):
    instance, _ = combination
    assert invoke("config", "validate", "--config", str(instance.config)) == 0
    cfg = load(instance.config, require_secrets=False, reads_settings=False)
    assert load_policy(cfg.policy_file).conversations == ()
    assert load_persons(cfg.identity_file).direct_addresses("discord") == frozenset()


def test_what_init_writes_has_a_judge_that_is_not_the_model_itself(combination):
    """Without one Nora ends at her start, which `nora config validate` does not say."""
    cfg = load(combination[0].config, require_secrets=False, reads_settings=False)
    assert cfg.endpoint("lesson_check", cfg.judge.model)[2] != cfg.endpoint(
        "dreamer", cfg.dreamer_model())[2]


@DOCKER_CLI
def test_docker_compose_takes_the_files_and_runs_what_was_chosen(combination):
    instance, services = combination
    compose = Compose(Host(), instance)
    checked = compose.ask("config", "--quiet")
    assert (checked.code, checked.err) == (0, "")
    assert {"db", "nora"} | services <= set(compose.ask("config", "--services").out.split())


def test_noras_own_verifier_knows_every_credential_that_init_makes(tmp_path):
    instance = made(tmp_path / "nora", "--platforms", ",".join(PLATFORMS),
                    "--capabilities", "voice")
    values = instance.env().values
    names = [pair for profile in (*PLATFORMS, "voice") for pair in credentials.pairs(profile)]
    assert len(names) == 5 * 3 + 2 + 3
    services = Services((ServiceRegistration(
        name=recogniser.lower().replace("_", "-"), contracts=frozenset({ContractName.SYSTEM})),
        values[recogniser]) for _, recogniser in names)
    for credential, recogniser in names:
        caller = services.identify(f"Bearer {values[credential]}")
        assert caller is not None
        assert caller.service.name == recogniser.lower().replace("_", "-")
    assert services.identify(f"Bearer {SERVICE_CREDENTIAL_PREFIX}{'a' * 43}") is None


def test_nora_starts_with_the_credentials_and_finds_each_bridge(tmp_path, monkeypatch):
    instance = made(tmp_path / "nora", "--platforms", ",".join(PLATFORMS),
                    "--capabilities", "voice")
    for name, value in instance.env().values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated")
    cfg = load(instance.config, reads_settings=False)
    registered = {one.name: one for one, _ in cfg.service_registrations()}
    assert set(registered) == {
        "discord-bridge-intake", "telegram-bridge-intake", "voice-wake"} | {
        f"{name}-bridge" for name in PLATFORMS}
    accounts = {one.platform_account for one in registered.values()} - {None}
    assert accounts == {f"{name}:{name}-acct-1" for name in PLATFORMS}
    assert cfg.api.private_host == "0.0.0.0"


def test_every_secret_is_made_once_and_none_is_said(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "discord,telegram", "--portal",
                    "--capabilities", "voice,presence")
    said = "".join(capsys.readouterr())
    values = instance.env().values
    secret = {name: value for name, value in values.items() if len(value) >= 32
              and name not in ("COMPOSE_PROFILES", "COMPOSE_PROJECT_NAME")}
    assert len(secret) >= 8 + 10 + 2 * 6 + 2 + 6 + 1
    assert len(set(secret.values())) == len(secret)
    assert not [name for name, value in secret.items() if value in said]
    assert len(values["ORY_KRATOS_SECRET_CIPHER"]) == 32
    assert stat.S_IMODE(instance.env_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(instance.folder.stat().st_mode) == 0o700
    assert "default" not in {values[f"{name}_BRIDGE_ACCOUNT_KEY"]
                             for name in ("DISCORD", "TELEGRAM")}


@pytest.mark.parametrize(("origin", "port", "override"), [
    ("http://localhost:3401", "3401", True), ("http://localhost:4000/", "4000", True),
    ("https://nora.example", "3401", False), ("https://nora.example:8443", "3401", True)])
def test_a_passkey_and_the_issuer_belong_to_the_address_that_was_given(
        tmp_path, origin, port, override):
    instance = made(tmp_path / "nora", "--origin", origin)
    cfg = load(instance.config, require_secrets=False, reads_settings=False)
    here = cfg.api.public.portal_origin
    assert here == validate_portal_origin(origin.rstrip("/")) == cfg.api.public.url
    assert instance.env().get("NORA_PORTAL_PORT") == port
    assert instance.override.exists() is override
    if override:
        changed = json.loads(instance.override.read_text().partition("\n")[2])["services"]
        assert json.loads(changed["kratos"]["environment"][
            "SELFSERVICE_METHODS_PASSKEY_CONFIG_RP_ORIGINS"]) == [here]
        assert changed["hydra"]["environment"] == Issuer(here, here).environment()
        assert ("--dev" in changed["hydra"].get("command", ())) is here.startswith("http://")


@pytest.mark.parametrize("origin", [
    "http://nora.example", "http://127.0.0.1:3401", "https://10.0.0.1", "https://a.example/path",
    "nora.example", "https://user@nora.example", "https://nora.example:port", "https://x y"])
def test_an_address_at_which_no_browser_makes_a_passkey_is_refused(origin):
    with pytest.raises(HostError):
        Origin.parse(origin)


@pytest.mark.parametrize("words", [
    ("--platforms", "irc"), ("--capabilities", "teleport"), ("--capabilities", "voice"),
    ("--timezone", "Nowhere/Land"), ("--tag", "v1 && x"), ("--registry", "Ghcr.io/$X"),
    ("--portal", "--origin", "http://nora.example"),
    ("--no-portal", "--origin", "https://nora.example")])
def test_a_wrong_wish_is_refused_and_writes_nothing(tmp_path, words, capsys):
    folder = tmp_path / "nora"
    assert main(["init", "--non-interactive", "--dir", str(folder), *words], FakeHost()) == 1
    assert capsys.readouterr().err.startswith("error: ") and not folder.exists()


def test_a_second_init_changes_nothing_without_force(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "discord")
    before = {path: path.read_bytes() for path in instance.folder.iterdir()}
    assert main(["init", "--non-interactive", "--dir", str(instance.folder)], FakeHost()) == 1
    assert "--force" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in instance.folder.iterdir()} == before


# ── going over an instance again ────────────────────────────────────────────────────────────────

@pytest.fixture
def lived_in(tmp_path):
    """An instance that somebody has used and changed by hand."""
    instance = made(tmp_path / "nora", "--platforms", "discord,telegram", "--capabilities",
                    "rustfs,firecrawl", "--origin", "https://nora.example", "--tag", "v9.0.1",
                    "--registry", "ghcr.io/example/nora-")
    document = instance.config.read_text().replace(
        'text = "nora"', 'text = "nori"  # what we call her').replace(
        "temperature = 0.7", "temperature = 0.2").replace(
        'url = "http://firecrawl-relay:3002"', 'url = "http://my-own:3002"')
    instance.config.write_text(document + """
[search.exa]
api_key_env = "MY_EXA_KEY"  # mine

[custody]
instance = "n"
public_key = "k"
master_key_file = "/app/state/master-key"
""")
    settings_now = settings.Settings.read(instance.config)
    settings_now.take_out(settings_now.for_the_database)  # as a first start does
    settings_now.write(instance.config)
    edit(instance.env_file, r"^NORA_PORTAL_PORT=.*", "NORA_PORTAL_PORT=8088  # my proxy's")
    edit(instance.env_file, r"^COMPOSE_PROFILES=(.*)", r"COMPOSE_PROFILES=\1,of-my-own")
    (instance.folder / "policy.toml").write_text('default = "deny"  # mine\n')
    return instance


def test_going_over_an_instance_without_a_choice_changes_no_setting(lived_in):
    before = {path.name: path.read_bytes() for path in lived_in.folder.iterdir()}
    made_again = ["init", "--non-interactive", "--force", "--dir", str(lived_in.folder)]
    assert main(made_again, FakeHost()) == 0
    for name in ("config.toml", ".env", "policy.toml", "identity.toml", "compose.yaml"):
        assert (lived_in.folder / name).read_bytes() == before[name], name
    [kept] = (lived_in.folder / "replaced").iterdir()
    assert (kept / "config.toml").read_bytes() == before["config.toml"]


def test_the_questions_offer_what_is_there(lived_in):
    asked: list[str] = []
    env, there = lived_in.env(), settings.Settings.read(lived_in.config)
    choice = choose(Wishes(), lambda question: asked.append(question) or "", Present.of(env, there))
    assert (choice.profiles, choice.moved, choice.new_timezone) == (
        "discord,telegram,portal,rustfs,firecrawl,of-my-own", False, False)
    said = "\n".join(asked)
    for default in ("[discord,telegram]", "[y]", "[https://nora.example]", "[rustfs,firecrawl]",
                    "[Europe/Paris]"):
        assert default in said
    answers = iter(["none", "n", "none", ""])
    assert choose(Wishes(), lambda _: next(answers), Present.of(env, there)
                  ).profiles == "of-my-own"


def test_the_web_app_is_added_to_an_instance_that_has_discord(tmp_path):
    instance = made(tmp_path / "nora", "--platforms", "discord")
    old = instance.env().values
    made(instance.folder, "--force", "--portal")
    new, cfg = instance.env().values, tomllib.loads(instance.config.read_text())
    assert new["COMPOSE_PROFILES"] == "discord,portal"
    assert {name: new[name] for name in old if name != "COMPOSE_PROFILES"} == {
        name: value for name, value in old.items() if name != "COMPOSE_PROFILES"}
    assert cfg["platforms"]["discord"]["enabled"] is True
    assert cfg["api"]["public"]["portal_origin"] == "http://localhost:3401"
    load(instance.config, require_secrets=False, reads_settings=False)


def test_only_what_a_flag_says_is_changed(lived_in):
    made(lived_in.folder, "--force", "--platforms", "telegram", "--no-portal", "--capabilities",
         "rustfs", "--tag", "v9.0.2")
    cfg, env = tomllib.loads(lived_in.config.read_text()), lived_in.env()
    assert env.get("COMPOSE_PROFILES") == "telegram,rustfs,of-my-own"
    assert (env.get("NORA_TAG"), env.get("NORA_PORTAL_PORT")) == ("v9.0.2", "8088")
    assert [name for name, one in cfg["platforms"].items() if one["enabled"]] == ["telegram"]
    assert (cfg["api"]["public"]["enabled"], cfg["identity"]["backend"]) == (False, "file")
    assert cfg["search"]["firecrawl"]["url"] == "" and cfg["llm"]["temperature"] == 0.2
    load(lived_in.config, require_secrets=False, reads_settings=False)


def test_the_address_moves_only_when_it_is_given(lived_in):
    made(lived_in.folder, "--force", "--origin", "https://other.example")
    cfg, env = tomllib.loads(lived_in.config.read_text()), lived_in.env()
    assert cfg["api"]["public"]["portal_origin"] == "https://other.example"
    assert (env.get("NORA_PORTAL_HOST"), env.get("NORA_PORTAL_PORT")) == ("other.example", "3401")


def test_an_instance_whose_config_is_lost_is_made_from_its_env(lived_in):
    lived_in.config.unlink()
    assert main(["init", "--non-interactive", "--force", "--dir", str(lived_in.folder)],
                FakeHost()) == 0
    cfg = tomllib.loads(lived_in.config.read_text())
    assert cfg["api"]["public"]["portal_origin"] == "https://nora.example"
    assert cfg["cognition"]["timezone"] == "Europe/Paris"
    assert lived_in.env().get("NORA_PORTAL_PORT") == "8088"


def test_an_override_of_somebodys_own_is_never_replaced(tmp_path, capsys):
    folder = tmp_path / "nora"
    folder.mkdir()
    mine = folder / "compose.override.yaml"
    mine.write_text("services: {nora: {mem_limit: 5g}}\n")
    here = ["init", "--non-interactive", "--dir", str(folder)]
    assert main(here, FakeHost()) == 1 and "--force" in capsys.readouterr().err
    assert main([*here, "--force", "--portal"], FakeHost()) == 1
    assert "is yours" in capsys.readouterr().err and [*folder.iterdir()] == [mine]
    assert main([*here, "--force"], FakeHost()) == 0
    assert main([*here, "--force", "--origin", "https://nora.example"], FakeHost()) == 0
    assert mine.read_text() == "services: {nora: {mem_limit: 5g}}\n"


@pytest.mark.parametrize(("volumes", "says"), [
    ("there", "docker volume rm"), ("unknown", "failed to connect to the docker API")])
def test_a_database_whose_password_may_be_lost_is_not_given_a_new_one(
        tmp_path, capsys, volumes, says):
    host = FakeHost(volumes=volumes)
    folder = tmp_path / "nora"
    assert main(["init", "--non-interactive", "--dir", str(folder)], host) == 1
    assert says in capsys.readouterr().err and not folder.exists()
    assert main(["init", "--non-interactive", "--dir", str(folder)], FakeHost(programs=())) == 0


def test_two_folders_and_two_names_never_share_a_database(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    found = [Instance.of(None, None), Instance.of(None, "work"),
             *(Instance.of(str(tmp_path / where / "nora"), None) for where in "ab")]
    names = [one.new_project() for one in found]
    assert names[0] == "nora-public" and len(set(names)) == 4
    with pytest.raises(HostError):
        Instance.of(None, "../up")


def test_the_questions_choose_what_the_flags_do_not(tmp_path):
    answers = iter(["discord, Telegram", "yes", "", "", "Asia/Tokyo"])
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        return next(answers)

    choice = choose(Wishes(), ask)
    assert (choice.profiles, choice.origin.text, choice.timezone) == (
        "discord,telegram,portal", "http://localhost:3401", "Asia/Tokyo")
    assert len(asked) == 5
    assert choose(Wishes(platforms="", portal=False, capabilities="", timezone="UTC"),
                  lambda _: pytest.fail("asked")).profiles == ""


# ── What is said twice is one ───────────────────────────────────────────────────────────────────

def test_the_compose_file_that_is_installed_is_the_published_one():
    assert compose_template() == (ROOT / "deploy/public/compose.yaml").read_text(), (
        "cp deploy/public/compose.yaml nora/host_cli/templates/compose.yaml")


def test_what_the_commands_know_of_nora_by_heart_is_what_she_says():
    assert credentials.PREFIX == SERVICE_CREDENTIAL_PREFIX
    assert set(settings.DECLARED) == set(SETTINGS)
    assert lifecycle.SOMEBODY in inspect.getsource(set_up_cli)


def test_the_public_half_that_is_read_back_is_the_one_that_was_made(tmp_path):
    path = tmp_path / "master-key"
    made_half = make_master_key(path)
    told = subprocess.run(  # noqa: S603 -- this Python with a fixed script
        [sys.executable, "-c", lifecycle.PUBLIC_HALF, str(path)],
        capture_output=True, text=True, check=True).stdout
    assert told == f"public_key {made_half.text}\n"
    assert FileMasterKey.read(path).public_half.text == made_half.text


# ── doctor ──────────────────────────────────────────────────────────────────────────────────────

def examined(instance: Instance, capsys, host: Host | None = None) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["doctor", "--dir", str(instance.folder)], host or FakeHost())
    said = capsys.readouterr().out
    assert not [name for name, value in instance.env().values.items()
                if len(value) >= 32 and value in said and "PROJECT" not in name]
    return code, said


def edit(path: Path, pattern: str, to: str) -> None:
    text, times = re.subn(pattern, to, path.read_text(), flags=re.M)
    assert times
    path.write_text(text)


PORTAL_SERVICES = ("public-door", "portal", "portal-relay", "portal-issuer", "kratos", "hydra")
FIRECRAWL = {"db", "nora", "http-egress", "firecrawl-relay", "firecrawl-api",
             "firecrawl-playwright", "firecrawl-redis"}


def test_doctor_finds_nothing_wrong_with_what_init_made(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--portal")
    assert examined(instance, capsys)[0] == 0
    running = FakeHost(running={"db", "nora", *PORTAL_SERVICES})
    code, said = examined(instance, capsys, running)
    assert code == 0 and "she runs, and her health answers" in said


@pytest.mark.parametrize(("parts", "says"), [
    (("", ()), "she has no model, so she answers nobody"),
    (("m", [("Telegram", "chat", "not_set_up", False)]), "Telegram has no account yet"),
    (("m", [("Telegram", "chat", "needs_you", True)]), "Telegram does not work: needs you"),
    (("m", [("OpenAI", "models", "not_working", True)]), "OpenAI does not work: not working"),
    (("m", [("OpenAI", "models", "not_set_up", True)]), "whose model she uses, has no key"),
    (("m", [("OpenAI", "models", "paused", True)]), "whose model she uses, is paused"),
])
def test_doctor_tells_what_her_healths_200_leaves_out(tmp_path, capsys, parts, says):
    instance = made(tmp_path / "nora", "--platforms", "telegram", "--portal")
    host = FakeHost(running={"db", "nora", "telegram-bridge", "bridge-projection",
                             *PORTAL_SERVICES}, parts=parts)
    code, said = examined(instance, capsys, host)
    assert code == 1 and says in said


def test_doctor_knows_the_states_by_the_names_that_she_gives_them():
    assert {*doctor.FAULTS, *doctor.MUTE} <= set(get_args(Standing))


def test_doctor_is_silent_on_what_is_not_chosen_and_on_what_is_well(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "telegram", "--portal")
    host = FakeHost(running={"db", "nora", "telegram-bridge", "bridge-projection",
                             *PORTAL_SERVICES}, parts=("m", [
        ("Telegram", "chat", "connected", True), ("Discord", "chat", "not_set_up", False),
        ("Signal", "chat", "paused", True),
        ("OpenAI", "models", "unknown", True), ("Google Maps", "maps", "needs_you", True)]))
    assert examined(instance, capsys, host)[0] == 0


def test_doctor_sees_a_start_that_stopped_halfway(tmp_path, capsys):
    instance = made(tmp_path / "nora")
    code, said = examined(instance, capsys, FakeHost(running={"db"}))
    assert code == 1 and "her last start did not end well" in said


def test_doctor_sees_a_change_that_she_has_not_taken_up(tmp_path, capsys):
    instance, host = made(tmp_path / "nora"), FakeHost()
    assert main(["up", "--dir", str(instance.folder)], host) == 0
    assert examined(instance, capsys, host)[0] == 0
    edit(instance.config, r'^text = "nora"$', 'text = "nori"')
    code, said = examined(instance, capsys, host)
    assert code == 1 and "a settings file is not as she last started" in said
    (instance.folder / "policy.toml").unlink()
    code, said = examined(instance, capsys, host)
    assert code == 2 and "policy.toml is missing" in said


def test_a_new_instance_has_a_group_and_its_example_of_a_room_is_one(tmp_path):
    """The web app can make no group while the file holds them, so without one the owner is stuck.
    """
    path = made(tmp_path / "nora", "--portal").folder / "policy.toml"
    policy = load_policy(path)
    assert policy.registry.primary_unit() == unit_address("default")
    text = path.read_text()
    at = text.index("# [[conversations]]")
    path.write_text(text[:at] + re.sub(r"^# ", "", text[at:], flags=re.M))
    policy = load_policy(path)
    assert [(room.unit, room.label) for room in policy.registry.rooms()] == [("default", "Family")]


@pytest.mark.parametrize(("file", "pattern", "to", "code", "says"), [
    (".env", r"^POSTGRES_PASSWORD=.*", "POSTGRES_PASSWORD=", 2, "POSTGRES_PASSWORD"),
    (".env", r"^DISCORD_BRIDGE_INTAKE_CREDENTIAL=.*", "", 2, "DISCORD_BRIDGE_INTAKE_CREDENTIAL"),
    (".env", r"^DISCORD_BRIDGE_RECOGNISER=.*", "DISCORD_BRIDGE_RECOGNISER=sha256:00", 1,
     "does not recognise"),
    (".env", r"^DISCORD_BOT_TOKEN=.*", "DISCORD_BOT_TOKEN=", 1, "waits for DISCORD_BOT_TOKEN"),
    (".env", r"^COMPOSE_PROFILES=.*", "COMPOSE_PROFILES=", 1, "not in COMPOSE_PROFILES"),
    (".env", r"^COMPOSE_PROFILES=.*", "COMPOSE_PROFILES=discord,telegram", 2,
     "telegram is in COMPOSE_PROFILES and not on"),
    (".env", r"^DISCORD_BRIDGE_ACCOUNT_KEY=.*", "DISCORD_BRIDGE_ACCOUNT_KEY=other", 1, "differ"),
    ("config.toml", r"^\[llm\]$", "[llm", 2, "not valid TOML"),
    ("policy.toml", r"^default.*", "default =", 2, "policy.toml cannot be read"),
])
def test_doctor_names_what_is_wrong(tmp_path, capsys, file, pattern, to, code, says):
    instance = made(tmp_path / "nora", "--platforms", "discord")
    edit(instance.env_file, r"^DISCORD_BOT_TOKEN=.*", "DISCORD_BOT_TOKEN=generated")
    assert examined(instance, capsys)[0] == 0, "nothing is wrong before"
    edit(instance.folder / file, pattern, to)
    found, said = examined(instance, capsys)
    assert found == code and says in said


@pytest.mark.parametrize("platform", ["discord", "telegram"])
def test_a_bots_token_can_be_given_in_the_web_app_and_doctor_asks_for_none(
        tmp_path, capsys, platform):
    instance = made(tmp_path / "nora", "--platforms", platform, "--portal")
    assert f"{platform}: give her its bot's token in the web app" in capsys.readouterr().out
    assert examined(instance, capsys)[0] == 0
    begin = f"{platform.upper()}_BRIDGE"
    values = instance.env().values
    assert values[f"{begin}_CONNECTION_URL"] == "http://nora:9110"
    service = load(instance.config, require_secrets=False,
                   reads_settings=False).api.services[f"{platform}-bridge"]
    assert (service.connection, service.recogniser_env) == (platform, f"NORA_SERVICE_{begin}")
    # Half of what asking her takes stops the bridge.
    edit(instance.env_file, rf"^{begin}_CONNECTION_CREDENTIAL=.*", "")
    code, said = examined(instance, capsys)
    assert code == 2 and f"{begin}_CONNECTION_CREDENTIAL" in said


def test_the_audio_controller_takes_discords_token_from_the_host_alone(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "discord", "--portal",
                    "--capabilities", "voice")
    assert "as DISCORD_BOT_TOKEN" in capsys.readouterr().out
    code, said = examined(instance, capsys)
    assert code == 1 and "waits for DISCORD_BOT_TOKEN" in said


def test_an_instance_whose_discord_bridge_cannot_ask_her_yet_still_runs(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "discord", "--portal")
    edit(instance.env_file, r"^(DISCORD_BRIDGE_CONNECTION_|NORA_SERVICE_DISCORD_).*", "")
    code, said = examined(instance, capsys)
    assert code == 1 and "waits for DISCORD_BOT_TOKEN" in said
    edit(instance.env_file, r"^DISCORD_BOT_TOKEN=.*", "DISCORD_BOT_TOKEN=generated")
    assert examined(instance, capsys)[0] == 0


def test_signal_is_linked_by_a_container_that_keeps_no_log(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "signal")
    step = capsys.readouterr().out.partition("- signal: ")[2].partition("\n- ")[0]
    command = step[step.index("docker run"):step.index("--link") + 6]
    assert "--log-driver none" in command
    volume = f"{instance.env().get('COMPOSE_PROJECT_NAME')}_signal-account:/data/signal-cli"
    assert f"-v {volume} " in command
    assert step.index("compose stop signal-bridge") < step.index("docker run") < step.index(
        f"nora up{instance.named}") < step.index("SIGNAL_ACCOUNT")


def test_whatsapp_is_linked_from_its_own_folder_of_the_bridges_image(tmp_path, capsys):
    """Compose also lists what the bridge waits for, in no order, so the first line is often the
    database's image."""
    made(tmp_path / "nora", "--platforms", "whatsapp")
    step = capsys.readouterr().out.partition("- whatsapp: ")[2].partition("\n- ")[0]
    command = step[step.index("docker run"):step.index("--pair") + 6]
    assert "--log-driver none -w /opt/whatsapp-bridge -v" in command
    assert command.endswith('| grep -m1 bridge)" node bridge.js --pair')


@pytest.mark.parametrize("platform", ["signal", "whatsapp"])
def test_the_command_that_links_takes_a_folder_of_any_name(tmp_path, capsys, platform):
    instance = made(tmp_path / "it's her nora & co", "--platforms", platform)
    line = next(line for line in capsys.readouterr().out.splitlines() if "compose stop" in line)
    assert shlex.split(line)[:3] == ["cd", str(instance.folder), "&&"]


def test_doctor_asks_for_no_number_where_an_account_is_linked(tmp_path, capsys):
    instance = made(tmp_path / "nora", "--platforms", "signal")
    for unknown in (FakeHost(), FakeHost(engine=None)):  # she is stopped, or Docker is
        assert "SIGNAL_ACCOUNT" not in examined(instance, capsys, unknown)[1]
    up = {"db", "nora", "bridge-projection", "signal-bridge"}
    code, said = examined(instance, capsys, FakeHost(running=up))
    assert code == 1 and "for SIGNAL_ACCOUNT in .env" in said
    code, said = examined(instance, capsys, FakeHost(running={*up, "signal-cli"}))
    assert code == 0 and "signal runs with the account that is linked" in said
    edit(instance.env_file, r"^SIGNAL_ACCOUNT=.*", "SIGNAL_ACCOUNT=+85290000123")
    code, said = examined(instance, capsys)
    assert code == 0 and "signal" not in said


@pytest.mark.parametrize("name", ["config.toml", "identity.toml", "policy.toml", "compose.yaml"])
def test_doctor_misses_a_file_that_is_gone(tmp_path, capsys, name):
    instance = made(tmp_path / "nora")
    (instance.folder / name).unlink()
    code, said = examined(instance, capsys)
    assert code == 2 and f"{name} is missing" in said


@pytest.mark.parametrize(("host", "code", "says"), [
    (FakeHost(programs=()), 2, "Docker does not answer"),
    (FakeHost(engine=None), 2, "Docker does not answer"),
    (FakeHost(engine="23.0.6"), 2, "too old"),
    (FakeHost(compose="2.20.0"), 2, "Compose 2.20.0 is too old"),
    (FakeHost(engine="27.5.1"), 2, "only Docker Engine 28 or later"),
    (FakeHost(config_code=1), 2, "refuses the files"),
    (FakeHost(running={"db", "nora"}), 1, "not running, or starting again and again"),
    (FakeHost(running=FIRECRAWL, health=503), 1, "her health answers 503"),
    (FakeHost(running=FIRECRAWL, health=None), 1, "does not answer"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_doctor_tells_what_docker_says(tmp_path, capsys, host, code, says):
    instance = made(tmp_path / "nora", "--capabilities", "firecrawl")
    found, said = examined(instance, capsys, host)
    assert found == code and says in said


def test_doctor_warns_of_an_env_file_that_others_can_read(tmp_path, capsys):
    instance = made(tmp_path / "nora")
    instance.env_file.chmod(0o644)
    code, said = examined(instance, capsys)
    assert code == 1 and "chmod 600" in said


def test_a_folder_that_was_there_keeps_its_rights_and_doctor_tells_who_can_open_it(
        tmp_path, capsys):
    folder = tmp_path / "shared"
    folder.mkdir()
    folder.chmod(0o755)
    instance = made(folder)
    assert "chmod 700" in capsys.readouterr().out
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    code, said = examined(instance, capsys)
    assert code == 1 and "chmod 700" in said


def test_doctor_where_nothing_is_set_up_ends_with_two(tmp_path, capsys):
    assert main(["doctor", "--dir", str(tmp_path)], FakeHost()) == 2
