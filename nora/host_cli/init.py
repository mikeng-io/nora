"""`nora init`: make an instance's folder, with every password and key it needs."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import available_timezones

from .credentials import fill_platform, fill_shared
from .docker import Host
from .files import EnvFile, Instance, compose_template, write, write_settings
from .lifecycle import say
from .names import (
    CAPABILITIES,
    DEFAULT_ORIGIN,
    DEFAULT_REGISTRY,
    PLATFORMS,
    PORTAL,
    HostError,
    Origin,
    checked_registry,
    checked_tag,
    chosen,
)
from .platforms import next_step, ordered
from .settings import Settings

_EMPTY_IDENTITY = """\
# Who people are: https://github.com/mikeng-io/nora/blob/master/identity.example.toml
# With the web app they are kept in the database, and this file stays empty.
"""
_EMPTY_POLICY = """\
# Who may talk to her, and where: https://github.com/mikeng-io/nora/blob/master/policy.example.toml
# What is not allowed here she does not answer. With the web app it is decided there.
default = "deny"
"""
_ENV_BEGINNING = """\
# Made by `nora init`. It holds passwords: keep it to yourself, and never commit it.
# What runs beside Nora and her database, by commas. `nora platform add` changes it.
COMPOSE_PROFILES=
# What Docker calls this Nora, and the volumes with everything she knows.
COMPOSE_PROJECT_NAME=
# The release. `nora upgrade --tag vX.Y.Z` changes it.
NORA_TAG=
NORA_IMAGE_REGISTRY=
NORA_CONFIG_DIR=.
TZ=

# The key of the model that [llm] of config.toml names
OMNIROUTE_API_KEY=
"""


@dataclass(frozen=True)
class Wishes:
    """What was asked for by flags; None where nothing was."""

    platforms: str | None = None
    portal: bool | None = None
    capabilities: str | None = None
    origin: str | None = None
    timezone: str | None = None
    tag: str | None = None
    registry: str | None = None


@dataclass(frozen=True)
class Choice:
    """What an instance is made of."""

    platforms: tuple[str, ...]
    capabilities: tuple[str, ...]
    origin: Origin | None
    timezone: str

    def __post_init__(self) -> None:
        if "voice" in self.capabilities and "discord" not in self.platforms:
            raise HostError("voice is hearing and speaking in Discord's channels, so it takes "
                            "the platform discord too")

    @property
    def profiles(self) -> str:
        return ordered({*self.platforms, *self.capabilities, *([PORTAL] if self.origin else [])})


def local_timezone() -> str:
    """This computer's zone by its name, or UTC where it cannot be told."""
    known = available_timezones()
    found = [os.environ.get("TZ", "").lstrip(":")]
    _, zoneinfo, name = os.path.realpath("/etc/localtime").partition("/zoneinfo/")
    found += [name] if zoneinfo else []
    with contextlib.suppress(OSError, UnicodeDecodeError):  # only some systems have it
        found.append(Path("/etc/timezone").read_text(encoding="utf-8").strip())
    return next((name for name in found if name in known), "UTC")


def choose(wishes: Wishes, ask: Callable[[str], str] | None) -> Choice:
    """The flags' word, else the answer to a question, else the default. `ask` is None where
    nobody is there to answer."""
    def answer(question: str, default: str) -> str:
        return (ask(f"{question} [{default or 'none'}]: ").strip() if ask else "") or default

    def among(given: str | None, question: str, names: tuple[str, ...], what: str
              ) -> tuple[str, ...]:
        return chosen(answer(f"{question} ({', '.join(names)})", "") if given is None else given,
                      names, what)

    platforms = among(wishes.platforms, "Chat platforms, by commas", PLATFORMS, "platform")
    portal = wishes.portal
    if wishes.origin and portal is False:
        raise HostError("--origin is where the web app is, and --no-portal leaves it out")
    if portal is None and wishes.origin:
        portal = True
    if portal is None:
        portal = answer("The web app, where you sign in and look after her? y/n",
                        "n").lower() in ("y", "yes")
    origin = None
    if portal:
        origin = Origin.parse(wishes.origin or answer(
            "The address people open it at; https:// for others than this computer",
            DEFAULT_ORIGIN))
    capabilities = among(wishes.capabilities, "Extras, by commas", CAPABILITIES, "extra")
    timezone = wishes.timezone or answer("Your time zone", local_timezone())
    if timezone not in available_timezones():
        raise HostError(f"no such time zone: {timezone}. Write one such as Europe/Paris, or UTC.")
    return Choice(platforms, capabilities, origin, timezone)


def init(instance: Instance, host: Host, wishes: Wishes, *, ask: Callable[[str], str] | None,
         force: bool) -> int:
    if instance.begun and not force:
        raise HostError(f"a Nora is set up in {instance.folder} already, and nothing was changed. "
                        "`--force` writes her settings anew; her passwords, her people and what "
                        "she knows stay.")
    choice = choose(wishes, ask)
    env = instance.env() if instance.env_file.is_file() else EnvFile(_ENV_BEGINNING)
    env.set("COMPOSE_PROJECT_NAME", env.get("COMPOSE_PROJECT_NAME") or instance.new_project())
    _refuse_a_lost_password(env, host)
    env.set("COMPOSE_PROFILES", choice.profiles)
    env.set("NORA_TAG", checked_tag(wishes.tag or env.get("NORA_TAG") or "latest"))
    env.set("NORA_IMAGE_REGISTRY", checked_registry(
        wishes.registry or env.get("NORA_IMAGE_REGISTRY") or DEFAULT_REGISTRY))
    env.set("NORA_CONFIG_DIR", ".")
    env.set("TZ", choice.timezone)
    settings = _settings(instance, choice, env)

    instance.folder.mkdir(parents=True, exist_ok=True)
    if instance.begun:
        say(f"What was there is kept in {_keep(instance)}")
    else:
        instance.folder.chmod(0o700)
    if "embedder" in choice.capabilities:
        (instance.folder / "models" / "embedder").mkdir(parents=True, exist_ok=True)
    env.write(instance.env_file)
    settings.write(instance.config)
    for name, text in (("identity.toml", _EMPTY_IDENTITY), ("policy.toml", _EMPTY_POLICY)):
        if not (instance.folder / name).exists():
            write_settings(instance.folder / name, text)
    write(instance.compose, compose_template(), mode=0o644)
    _write_override(instance, choice.origin)
    _tell(instance, choice, settings, env)
    return 0


def _settings(instance: Instance, choice: Choice, env: EnvFile) -> Settings:
    """config.toml, and into `env` what goes with it."""
    settings = Settings.new(choice.timezone)
    if choice.origin:
        settings.add_portal(choice.origin)
        env.heading("Where the web app is. Passkeys belong to that host, so it is chosen for good.")
        env.set("NORA_PORTAL_HOST", choice.origin.host)
        env.set("NORA_PORTAL_PORT", str(choice.origin.published_port))
    fill_shared(env, choice.profiles.split(","))
    for platform in choice.platforms:
        settings.add_platform(platform, fill_platform(env, platform))
    for capability in choice.capabilities:
        settings.add_capability(capability)
    if "embedder" in choice.capabilities:
        env.set("EMBEDDER_MODELS_DIR", "./models/embedder")
    if instance.config.is_file():
        settings.carry(Settings.read(instance.config))
    return settings


def _refuse_a_lost_password(env: EnvFile, host: Host) -> None:
    """A new password does not open the database that an earlier folder's volume holds."""
    volume = f"{env.get('COMPOSE_PROJECT_NAME')}_db-data"
    if env.get("POSTGRES_PASSWORD") or not host.has("docker"):
        return
    if host.run(["docker", "volume", "inspect", volume], keep=True).code == 0:
        raise HostError(f"Docker still has the database of an earlier Nora ({volume}), and only "
                        "the .env she had opens it. Put that file back, or choose another "
                        "--instance. If nothing in it matters, delete it yourself: "
                        f"docker volume rm {volume}")


def _keep(instance: Instance) -> Path:
    """Copy what is about to be written over."""
    folder = instance.folder / "replaced" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    folder.mkdir(parents=True, mode=0o700)
    folder.parent.chmod(0o700)
    for path in (instance.env_file, instance.config, instance.compose, instance.override):
        if path.is_file():
            shutil.copy2(path, folder / path.name)
    return folder


def _write_override(instance: Instance, origin: Origin | None) -> None:
    """compose.yaml knows the web app at https:// and a name. Another address is said here."""
    if origin is None or origin.plain:
        instance.override.unlink(missing_ok=True)
        return
    page = f"{origin.text}/sign-in/issuer"
    hydra: dict[str, object] = {"environment": {
        "URLS_SELF_ISSUER": origin.text, "URLS_LOGIN": f"{page}/login",
        "URLS_CONSENT": f"{page}/consent", "URLS_ERROR": f"{page}/error"}}
    if origin.scheme == "http":  # which it takes in this mode alone
        hydra["command"] = ["serve", "all", "--dev", "-c", "/etc/hydra/hydra.yaml"]
    model = {"services": {
        "kratos": {"environment": {
            "SELFSERVICE_METHODS_PASSKEY_CONFIG_RP_ORIGINS": json.dumps([origin.text])}},
        "hydra": hydra}}
    write(instance.override, f"# Made by `nora init`, because the web app is at {origin.text}.\n"
          + json.dumps(model, indent=2) + "\n", mode=0o644)


def _tell(instance: Instance, choice: Choice, settings: Settings, env: EnvFile) -> None:
    say(f"Nora is set up in {instance.folder}")
    say(f"  runs     {choice.profiles or 'Nora and her database alone'}")
    if choice.origin:
        say(f"  web app  {choice.origin.text}")
    steps = [next_step(platform, instance, env) for platform in choice.platforms]
    if not settings.get("llm.base_url"):
        steps.insert(0, f"a model: base_url and model under [llm] in {instance.config}, and its "
                        "key in .env as OMNIROUTE_API_KEY. Until then she runs and answers nobody")
        steps.insert(1, "a second model that checks what she learns: model under [judge] there")
    if "presence" in choice.capabilities:
        steps.append("presence: LIFE360_AUTH_TOKEN in .env"
                     + (", and [presence] managed_circle_ids in config.toml" if choice.origin
                        else ""))
    if "embedder" in choice.capabilities:
        steps.append(f"embedder: its two model files in {instance.folder}/models/embedder")
    if "voice" in choice.capabilities:
        steps.append("voice: she hears; to speak she takes [speech.tts] in config.toml")
    if "firecrawl" in choice.capabilities:
        steps.append("firecrawl: [search] enabled with a provider, and that one's key in .env")
    if choice.origin and "rustfs" not in choice.capabilities:
        steps.append("the web app shows no files of hers without the extra rustfs")
    if not choice.origin:
        steps.append("people and rooms: identity.toml and policy.toml, for she answers only "
                     "where it is allowed")
    say("Next:")
    for step in steps:
        say(f"- {step}")
    say(f"- start her: nora up{instance.named}")
