"""The way a stranger sets Nora up, command by command as they type it: each in a process of its
own, in an empty folder, with this computer's Docker. Nothing is started and no image is fetched."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from nora.config import load
from nora.host_cli.docker import OLD_ENGINE
from nora.host_cli.files import EnvFile
from nora.host_cli.names import PLATFORMS
from tests.unit.test_installed_ory import DOCKER_CLI

WEB_APP = "http://localhost:3401"
PORTAL_SERVICES = {"public-door", "portal", "portal-relay", "portal-issuer", "kratos", "hydra"}
#: The command as it is installed. `python -m nora` would take a folder `nora` beside it for hers.
NORA = Path(sys.executable).with_name("nora")
#: What a shell has that knows nothing of Nora: a variable set here would count before `.env`.
SHELL = {name: value for name, value in os.environ.items()
         if name in ("PATH", "HOME", "LANG", "TMPDIR") or name.startswith("DOCKER_")}


@dataclass
class Stranger:
    """Somebody at a computer, with one folder for Nora, and all that her commands told them."""

    folder: Path
    said: list[str] = field(default_factory=list)

    def types(self, *words: str) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(  # noqa: S603 -- the installed `nora` with words of this file
            [NORA, *words], cwd=self.folder.parent, env=SHELL, text=True,
            capture_output=True, stdin=subprocess.DEVNULL, check=False)
        self.said += [done.stdout, done.stderr]
        return done

    def nora(self, *words: str) -> None:
        """A command that has to succeed on this folder."""
        done = self.types(*words, "--dir", str(self.folder))
        assert done.returncode == 0, done.stderr

    def docker_compose(self, *words: str) -> str:
        """As they type it in the folder, where Compose finds the files and `.env` by itself."""
        done = subprocess.run(  # noqa: S603 -- `docker` with words of this file
            [shutil.which("docker") or "docker", "compose", *words], cwd=self.folder, env=SHELL,
            text=True, capture_output=True, stdin=subprocess.DEVNULL, check=False)
        # It warns of a variable that has no value, and Nora's file is to need none that is missing.
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout

    @property
    def env(self) -> EnvFile:
        return EnvFile.read(self.folder / ".env")

    @property
    def settings(self) -> dict[str, Any]:
        return tomllib.loads((self.folder / "config.toml").read_text())


def takes_the_settings(stranger: Stranger, platforms: set[str], *, portal: bool) -> None:
    """Nora takes config.toml as it stands, with what was chosen on and the rest off."""
    config = stranger.folder / "config.toml"
    validated = stranger.types("config", "validate", "--config", str(config))
    assert (validated.returncode, validated.stdout) == (0, f"ok — {config} is valid\n"), (
        validated.stderr)
    cfg = load(config, require_secrets=False, reads_settings=False)
    assert {name for name in PLATFORMS if getattr(cfg.platforms, name).enabled} == platforms
    assert cfg.api.public.enabled is portal
    assert cfg.identity.backend == ("managed" if portal else "file")
    assert stranger.settings["settings"] == {"source": "database"}


def takes_the_files(stranger: Stranger, platforms: set[str], *, portal: bool) -> None:
    """Docker Compose takes the files, runs what was chosen alone, and opens it to nobody else."""
    stranger.docker_compose("config", "--quiet")
    services = json.loads(stranger.docker_compose("config", "--format", "json"))["services"]
    assert {"db", "nora"} <= set(services)
    assert {name for name in PLATFORMS if f"{name}-bridge" in services} == platforms
    assert PORTAL_SERVICES & set(services) == (PORTAL_SERVICES if portal else set())
    published = {(port.get("host_ip"), port["published"])
                 for one in services.values() for port in one.get("ports", ())}
    assert published == {("127.0.0.1", "9100"), *([("127.0.0.1", "3401")] if portal else [])}


def doctor_finds(stranger: Stranger, *waits: str) -> None:
    """`nora doctor` warns that a platform waits for each of `waits`, and of nothing else."""
    done = stranger.types("doctor", "--dir", str(stranger.folder))
    warned = re.findall(r"^warn   (.*)$", done.stdout, re.M)
    assert (done.returncode, done.stderr) == (1 if warned else 0, ""), done.stdout
    # How old the Docker of this computer is says nothing of what was set up.
    hers = [text for text in warned if text != OLD_ENGINE]
    assert [re.findall(r"waits for (\w+) in \.env", text) for text in hers] == [
        [name] for name in waits]


def nothing_secret_was_said(stranger: Stranger) -> None:
    secret = {name: value for name, value in stranger.env.values.items()
              if len(value) >= 32 and not name.startswith("COMPOSE_")}
    assert {"POSTGRES_PASSWORD", "NORA_OPERATOR_TOKEN", "MEDIA_ENCRYPTION_KEY"} <= set(secret)
    said = "".join(stranger.said)
    assert "Nora is set up in" in said
    assert not [name for name, value in secret.items() if value in said]


@dataclass(frozen=True)
class Profile:
    words: tuple[str, ...]
    platform: str
    portal: bool
    waits: tuple[str, ...] = ()


PROFILES = {
    "discord": Profile(("--platforms", "discord", "--no-portal"), "discord", False,
                       ("DISCORD_BOT_TOKEN",)),
    "telegram+portal": Profile(("--platforms", "telegram", "--portal"), "telegram", True),
    "whatsapp+portal": Profile(("--platforms", "whatsapp", "--portal"), "whatsapp", True),
}


@pytest.fixture(scope="module", params=PROFILES)
def installed(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Stranger, Profile]:
    profile = PROFILES[request.param]
    stranger = Stranger(tmp_path_factory.mktemp("home") / "nora")
    stranger.nora("init", "--non-interactive", *profile.words)
    return stranger, profile


def test_nora_takes_what_init_wrote_for_the_profile(
    installed: tuple[Stranger, Profile],
) -> None:
    stranger, profile = installed
    takes_the_settings(stranger, {profile.platform}, portal=profile.portal)
    nothing_secret_was_said(stranger)


@DOCKER_CLI
def test_docker_compose_and_doctor_take_what_init_wrote_for_the_profile(
    installed: tuple[Stranger, Profile],
) -> None:
    stranger, profile = installed
    takes_the_files(stranger, {profile.platform}, portal=profile.portal)
    doctor_finds(stranger, *profile.waits)
    nothing_secret_was_said(stranger)


def test_the_web_app_comes_with_its_secrets_and_belongs_to_this_computer(
    installed: tuple[Stranger, Profile],
) -> None:
    stranger, profile = installed
    values, override = stranger.env.values, stranger.folder / "compose.override.yaml"
    ory = {name for name, value in values.items() if name.startswith("ORY_") and value}
    if not profile.portal:
        assert (ory, override.exists()) == (set(), False)
        return
    assert ory == {
        "ORY_KRATOS_DB_PASSWORD", "ORY_KRATOS_SECRET_DEFAULT", "ORY_KRATOS_SECRET_COOKIE",
        "ORY_KRATOS_SECRET_PAGINATION", "ORY_KRATOS_SECRET_CIPHER", "ORY_HYDRA_DB_PASSWORD",
        "ORY_HYDRA_SECRET_SYSTEM", "ORY_HYDRA_SECRET_COOKIE", "ORY_HYDRA_PAIRWISE_SALT"}
    assert stranger.settings["api"]["public"]["portal_origin"] == WEB_APP
    services = json.loads(override.read_text().partition("\n")[2])["services"]
    assert json.loads(services["kratos"]["environment"][
        "SELFSERVICE_METHODS_PASSKEY_CONFIG_RP_ORIGINS"]) == [WEB_APP]
    assert services["hydra"]["environment"]["URLS_SELF_ISSUER"] == WEB_APP
    # Telegram's bridge asks Nora for the token that is given in the web app; WhatsApp has none.
    assert values.get("TELEGRAM_BRIDGE_CONNECTION_URL") == (
        "http://nora:9110" if profile.platform == "telegram" else None)


@DOCKER_CLI
def test_an_instance_goes_from_discord_to_telegram_and_keeps_what_somebody_wrote(
    tmp_path: Path,
) -> None:
    stranger = Stranger(tmp_path / "nora")

    def stands(*platforms: str) -> None:
        takes_the_settings(stranger, set(platforms), portal=False)
        takes_the_files(stranger, set(platforms), portal=False)
        assert stranger.env.get("COMPOSE_PROFILES") == ",".join(platforms)

    stranger.nora("init", "--non-interactive", "--platforms", "discord", "--no-portal")
    stands("discord")
    config, env_file = stranger.folder / "config.toml", stranger.folder / ".env"
    written = config.read_text()
    assert "temperature = 0.7\n" in written
    config.write_text(written.replace("temperature = 0.7\n", "temperature = 0.2  # calmer\n"))
    env_file.write_text(env_file.read_text() + "OF_MY_OWN=kept  # mine\n")
    first = stranger.env.values

    stranger.nora("platform", "add", "telegram")
    stands("discord", "telegram")
    stranger.nora("platform", "remove", "discord")
    stands("telegram")
    before = {path: path.read_bytes() for path in (config, env_file)}
    stranger.nora("init", "--non-interactive", "--force")
    assert {path: path.read_bytes() for path in before} == before
    stands("telegram")

    assert "temperature = 0.2  # calmer\n" in config.read_text()
    assert "OF_MY_OWN=kept  # mine\n" in env_file.read_text()
    # Discord's too, so that it can come back.
    now = stranger.env.values
    assert {name: now.get(name) for name in first if name != "COMPOSE_PROFILES"} == {
        name: value for name, value in first.items() if name != "COMPOSE_PROFILES"}

    doctor_finds(stranger, "TELEGRAM_BOT_TOKEN")
    token = f"123456789:{'made-up-' * 5}"
    env_file.write_text(re.sub(r"^TELEGRAM_BOT_TOKEN=.*\n", "", env_file.read_text(), flags=re.M)
                        + f"TELEGRAM_BOT_TOKEN={token}\n")
    doctor_finds(stranger)
    assert token in stranger.env.values.values()
    nothing_secret_was_said(stranger)
