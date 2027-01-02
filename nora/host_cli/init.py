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

from .credentials import fill_shared
from .docker import Host
from .files import EnvFile, Instance, compose_template, write, write_settings
from .lifecycle import profiles_of, say
from .names import (
    CAPABILITIES,
    DEFAULT_ORIGIN,
    DEFAULT_REGISTRY,
    PLATFORMS,
    PORTAL,
    PORTAL_PORT,
    HostError,
    Origin,
    checked_registry,
    checked_tag,
    chosen,
)
from .platforms import next_step, ordered, switch_on
from .settings import Settings

#: How a compose.override.yaml begins that is this command's to change.
_MADE_HERE = "# Made by `nora init`"
_EMPTY_IDENTITY = """\
# Who people are: https://github.com/mikeng-io/nora/blob/master/identity.example.toml
# With the web app they are kept in the database, and this file stays empty.
"""
_EMPTY_POLICY = """\
# Who may talk to her, and where: https://github.com/mikeng-io/nora/blob/master/policy.example.toml
# What is not allowed she does not answer. With the web app, who may do what is decided there; her
# groups and rooms stand here, and `nora up` takes up what you change.
default = "deny"

# A group: some people and their rooms. What she learns in one is never told in another.
[units.default]
primary = true
# name = "The family"  # what people see; without it, "Default"

# A room of it, by the id its platform gives it:
# [[conversations]]
# platform = "telegram"
# id = "-1001234567890"
# unit = "default"
# label = "Family"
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
class Present:
    """What an instance is now: the default of every choice, so that going over it again drops
    nothing that nobody asked to drop."""

    platforms: tuple[str, ...] = ()
    portal: bool = False
    capabilities: tuple[str, ...] = ()
    others: tuple[str, ...] = ()
    origin: str = ""
    timezone: str = ""

    @classmethod
    def of(cls, env: EnvFile, settings: Settings | None) -> Present:
        profiles = profiles_of(env)
        return cls(
            platforms=tuple(name for name in PLATFORMS if name in profiles or (
                settings is not None and settings.platform_on(name))),
            portal=PORTAL in profiles or (
                settings is not None and settings.get("api.public.enabled") is True),
            capabilities=tuple(name for name in CAPABILITIES if name in profiles),
            others=tuple(name for name in profiles
                         if name not in (*PLATFORMS, PORTAL, *CAPABILITIES)),
            origin=str((settings and settings.get("api.public.portal_origin")) or _origin_of(env)),
            timezone=env.get("TZ") or str(
                (settings and settings.get("cognition.timezone")) or ""))


def _origin_of(env: EnvFile) -> str:
    """The web app's address as `.env` alone has it."""
    host, port = env.get("NORA_PORTAL_HOST"), env.get("NORA_PORTAL_PORT") or PORTAL_PORT
    if not host:
        return ""
    return f"http://localhost:{port}" if host == "localhost" else f"https://{host}"


@dataclass(frozen=True)
class Choice:
    """What an instance is made of. `moved` and `new_timezone` say that the address of the web
    app and the zone are not those it has."""

    platforms: tuple[str, ...]
    capabilities: tuple[str, ...]
    origin: Origin | None
    timezone: str
    others: tuple[str, ...] = ()
    moved: bool = True
    new_timezone: bool = True

    def __post_init__(self) -> None:
        if "voice" in self.capabilities and "discord" not in self.platforms:
            raise HostError("voice is hearing and speaking in Discord's channels, so it takes "
                            "the platform discord too")

    @property
    def profiles(self) -> str:
        return ordered({*self.platforms, *self.capabilities, *self.others,
                        *([PORTAL] if self.origin else [])})


def local_timezone() -> str:
    """This computer's zone by its name, or UTC where it cannot be told."""
    known = available_timezones()
    found = [os.environ.get("TZ", "").lstrip(":")]
    _, zoneinfo, name = os.path.realpath("/etc/localtime").partition("/zoneinfo/")
    found += [name] if zoneinfo else []
    with contextlib.suppress(OSError, UnicodeDecodeError):  # only some systems have it
        found.append(Path("/etc/timezone").read_text(encoding="utf-8").strip())
    return next((name for name in found if name in known), "UTC")


def choose(wishes: Wishes, ask: Callable[[str], str] | None,
           present: Present = Present()) -> Choice:  # noqa: B008 -- frozen
    """The flags' word, else the answer to a question, else what is there, else the default.
    `ask` is None where nobody is there to answer."""
    def answer(question: str, default: str) -> str:
        return (ask(f"{question} [{default or 'none'}]: ").strip() if ask else "") or default

    def among(given: str | None, question: str, names: tuple[str, ...], what: str,
              there: tuple[str, ...]) -> tuple[str, ...]:
        return chosen(answer(f"{question}, or none ({', '.join(names)})", ",".join(there))
                      if given is None else given, names, what)

    platforms = among(wishes.platforms, "Chat platforms, by commas", PLATFORMS, "platform",
                      present.platforms)
    portal = wishes.portal
    if wishes.origin and portal is False:
        raise HostError("--origin is where the web app is, and --no-portal leaves it out")
    if portal is None and wishes.origin:
        portal = True
    if portal is None:
        portal = answer("The web app, where you sign in and look after her? y/n",
                        "y" if present.portal else "n").lower() in ("y", "yes")
    origin, address = None, ""
    if portal:
        address = wishes.origin or answer(
            "The address people open it at; https:// for others than this computer",
            present.origin or DEFAULT_ORIGIN)
        origin = Origin.parse(address)
    capabilities = among(wishes.capabilities, "Extras, by commas", CAPABILITIES, "extra",
                         present.capabilities)
    timezone = wishes.timezone or answer("Your time zone", present.timezone or local_timezone())
    if timezone not in available_timezones():
        raise HostError(f"no such time zone: {timezone}. Write one such as Europe/Paris, or UTC.")
    return Choice(
        platforms, capabilities, origin, timezone, present.others,
        moved=bool(origin) and (bool(wishes.origin) or address != present.origin),
        new_timezone=bool(wishes.timezone) or timezone != present.timezone)


def init(instance: Instance, host: Host, wishes: Wishes, *, ask: Callable[[str], str] | None,
         force: bool) -> int:
    if instance.is_set_up and not force:
        raise HostError(f"a Nora is set up in {instance.folder} already, and nothing was changed. "
                        "`--force` goes over it again: what no flag says stays as it is, and so "
                        "do her passwords, her people and what she knows.")
    env = instance.env() if instance.env_file.is_file() else EnvFile(_ENV_BEGINNING)
    settings = Settings.read(instance.config) if instance.config.is_file() else None
    present = Present.of(env, settings)
    choice = choose(wishes, ask, present)
    _refuse_to_replace_an_override(instance, choice)
    env.fill("COMPOSE_PROJECT_NAME", instance.new_project())
    _refuse_a_lost_password(env, host)
    env.set("COMPOSE_PROFILES", choice.profiles)
    env.set("NORA_TAG", checked_tag(wishes.tag or env.get("NORA_TAG") or "latest"))
    env.set("NORA_IMAGE_REGISTRY", checked_registry(
        wishes.registry or env.get("NORA_IMAGE_REGISTRY") or DEFAULT_REGISTRY))
    env.fill("NORA_CONFIG_DIR", ".")
    env.set("TZ", choice.timezone)
    settings = _settle(settings, choice, present, env)

    ours = not instance.folder.exists()
    instance.folder.mkdir(parents=True, exist_ok=True)
    if ours:
        instance.folder.chmod(0o700)
    if instance.is_set_up:
        say(f"What was there is kept in {_keep(instance)}")
    if "embedder" in choice.capabilities:
        (instance.folder / "models" / "embedder").mkdir(parents=True, exist_ok=True)
    env.write(instance.env_file)
    settings.write(instance.config)
    for name, text in (("identity.toml", _EMPTY_IDENTITY), ("policy.toml", _EMPTY_POLICY)):
        if not (instance.folder / name).exists():
            write_settings(instance.folder / name, text)
    write(instance.compose, compose_template(), mode=0o644)
    _write_override(instance, choice)
    _tell(instance, choice, settings, env)
    return 0


def _settle(there: Settings | None, choice: Choice, present: Present, env: EnvFile) -> Settings:
    """config.toml, and `env`, with the choice in them; what it does not change is left alone."""
    settings = there or Settings.new(choice.timezone)
    if there and choice.new_timezone:
        settings.set("cognition.timezone", choice.timezone)
    if choice.origin:
        moved = choice.moved or settings.get("api.public.portal_origin") is None
        settings.add_portal(choice.origin if moved else None)
        env.heading("Where the web app is. Passkeys belong to that host, so it is chosen for good.")
        note = env.set if choice.moved else env.fill
        note("NORA_PORTAL_HOST", choice.origin.host)
        note("NORA_PORTAL_PORT", str(choice.origin.published_port))
    elif present.portal:
        settings.remove_portal()
    fill_shared(env, choice.profiles.split(","))
    for name in choice.platforms:
        switch_on(env, settings, name)
    for name in set(present.platforms) - set(choice.platforms):
        settings.remove_platform(name)
    for name in choice.capabilities:
        settings.add_capability(name, new=there is None or name not in present.capabilities)
    for name in set(present.capabilities) - set(choice.capabilities):
        settings.remove_capability(name)
    if "embedder" in choice.capabilities:
        env.fill("EMBEDDER_MODELS_DIR", "./models/embedder")
    return settings


def _refuse_a_lost_password(env: EnvFile, host: Host) -> None:
    """A new password does not open the database that an earlier folder's volume holds."""
    volume = f"{env.get('COMPOSE_PROJECT_NAME')}_db-data"
    if env.get("POSTGRES_PASSWORD") or not host.has("docker"):
        return
    found = host.run(["docker", "volume", "inspect", volume], keep=True)
    if found.code and "no such volume" in found.err.lower():
        return
    if found.code:
        raise HostError("Docker does not say whether it has the database of an earlier Nora, whose "
                        f"password would be lost: {found.why}. Start Docker, and run this again.")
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


def _is_somebodys(override: Path) -> bool:
    """Whether the file is there and not `init`'s own."""
    return override.exists() and not override.read_text(
        encoding="utf-8", errors="replace").startswith(_MADE_HERE)


def _refuse_to_replace_an_override(instance: Instance, choice: Choice) -> None:
    if choice.origin and choice.moved and not choice.origin.plain and _is_somebodys(
            instance.override):
        raise HostError(f"{instance.override} is yours, and the web app at {choice.origin.text} "
                        "needs a file of that name. Move yours aside, run this again, and then add "
                        "to the new one what was in it. Nothing was changed.")


def _write_override(instance: Instance, choice: Choice) -> None:
    """Say what compose.yaml cannot: a web app that is not at https:// and a name alone."""
    origin = choice.origin
    if _is_somebodys(instance.override):
        return
    if origin is None or origin.plain:
        instance.override.unlink(missing_ok=True)
        return
    if instance.override.exists() and not choice.moved:
        return
    page = f"{origin.text}/sign-in/issuer"
    hydra: dict[str, object] = {"environment": {
        "URLS_SELF_ISSUER": origin.text, "URLS_LOGIN": f"{page}/login",
        "URLS_CONSENT": f"{page}/consent", "URLS_ERROR": f"{page}/error",
        "URLS_DEVICE_VERIFICATION": f"{page}/code", "URLS_DEVICE_SUCCESS": f"{page}/approved",
        "WEBFINGER_OIDC_DISCOVERY_CLIENT_REGISTRATION_URL": f"{origin.text}/oauth2/register"}}
    if origin.scheme == "http":  # which it takes in this mode alone
        hydra["command"] = ["serve", "all", "--dev", "-c", "/etc/hydra/hydra.yaml"]
    model = {"services": {
        "kratos": {"environment": {
            "SELFSERVICE_METHODS_PASSKEY_CONFIG_RP_ORIGINS": json.dumps([origin.text])}},
        "hydra": hydra}}
    write(instance.override, f"{_MADE_HERE}, because the web app is at {origin.text}.\n"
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
    if instance.open_to_others:
        steps.append(f"others on this computer can open the folder: chmod 700 {instance.folder}")
    say("Next:")
    for step in steps:
        say(f"- {step}")
    say(f"- start her: nora up{instance.named}")
