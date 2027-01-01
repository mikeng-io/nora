"""Adding a chat platform to an instance, and taking one away."""

from __future__ import annotations

import shlex

from .credentials import GIVEN, account_key, fill_platform, given_in_the_web_app
from .docker import Compose, Host, need_docker, need_safe_docker
from .files import EnvFile, Instance
from .lifecycle import profiles_of, say, take_up
from .names import CAPABILITIES, PLATFORMS, PORTAL, HostError
from .settings import Settings


def ordered(profiles: set[str]) -> str:
    """COMPOSE_PROFILES, always in one order; a word of somebody's own stays at the end."""
    known = [name for name in (*PLATFORMS, PORTAL, *CAPABILITIES) if name in profiles]
    return ",".join([*known, *sorted(profiles - set(known))])


def next_step(platform: str, instance: Instance, env: EnvFile) -> str:
    """What only a person can do for it."""
    if given_in_the_web_app(platform, env, profiles_of(env)):
        return f"{platform}: give her its bot's token in the web app"
    project, folder = env.get("COMPOSE_PROJECT_NAME"), shlex.quote(str(instance.folder))
    if platform == "signal":
        # Out of Docker's logs, as below; `docker compose run` cannot turn them off.
        return (f"signal: once she runs, link her to the Signal app of a phone "
                f"(Settings, Linked devices)\n"
                f"  cd {folder} && docker compose stop signal-bridge\n"
                f"  docker run --rm -it --log-driver none --platform linux/amd64 "
                f"-v {project}_signal-account:/data/signal-cli \\\n"
                f'    "$(docker compose config --images signal-bridge | grep -m1 signal)" --link\n'
                f"  nora up{instance.named}\n"
                f"  Where several accounts are linked, first put the number of hers in "
                f"{instance.env_file} as {GIVEN[platform]}")
    if name := GIVEN.get(platform):
        return (f"{platform}: put its bot's token in {instance.env_file} as {name}, "
                f"and run: nora up{instance.named}")
    if platform == "whatsapp" and PORTAL in profiles_of(env):
        return "whatsapp: link her phone in the web app, under Connections in the control panel"
    if platform == "whatsapp":
        # Out of Docker's logs: the code is as good as a password. Compose lists the images of what
        # the bridge waits for too, in no order, so its own is asked for by name.
        return (f"whatsapp: once she runs, link her with a QR code\n"
                f"  cd {folder} && docker compose stop whatsapp-bridge\n"
                f"  docker run --rm -it --log-driver none "
                f"-w /opt/whatsapp-bridge -v {project}_whatsapp-session:/app/session \\\n"
                f'    "$(docker compose config --images whatsapp-bridge | grep -m1 bridge)" '
                f"node bridge.js --pair\n"
                f"  docker compose up -d whatsapp-bridge")
    return (f"{platform}: its bridge waits for a signed-in session, as "
            "docs/operations/platforms.md of the repository says")


def switch_on(env: EnvFile, settings: Settings, name: str) -> None:
    """Both halves of a platform, under the account key that is there already."""
    kept = settings.get(f"platforms.{name}.account_key")
    key = fill_platform(env, name, str(kept) if kept not in (None, "", "default") else "")
    settings.add_platform(name, key)


def add(instance: Instance, host: Host, name: str) -> int:
    _known(name)
    env, settings = instance.opened().env(), Settings.read(instance.config)
    switch_on(env, settings, name)
    env.set("COMPOSE_PROFILES", ordered({*profiles_of(env), name}))
    env.write(instance.env_file)
    settings.write(instance.config)
    say(f"{name} is on.")
    if not env.get(GIVEN.get(name, "")):
        say(f"Next: {next_step(name, instance, env)}")
    return _reconcile(instance, host)


def remove(instance: Instance, host: Host, name: str) -> int:
    """Its containers go. Its credentials and its volumes stay, so that it can come back."""
    _known(name)
    env, settings = instance.opened().env(), Settings.read(instance.config)
    before = profiles_of(env)
    if name not in before and not settings.platform_on(name):
        say(f"{name} is off already.")
        return 0
    if name == "discord" and "voice" in before:
        raise HostError("voice is on, and she hears and speaks in Discord's channels alone: take "
                        f"`voice` out of COMPOSE_PROFILES in {instance.env_file} first")
    settings.remove_platform(name)
    env.set("COMPOSE_PROFILES", ordered({*before} - {name}))
    env.write(instance.env_file)
    settings.write(instance.config)
    say(f"{name} is off. What its bridge kept stays in Docker's volumes.")
    return _reconcile(instance, host)


def _known(name: str) -> None:
    if name not in PLATFORMS:
        raise HostError(f"no such platform: {name}. There are {', '.join(PLATFORMS)}.")


def _reconcile(instance: Instance, host: Host) -> int:
    """Stop what is not chosen, also where she does not run. Take up the rest where she does."""
    compose, profiles = Compose(host, instance), profiles_of(instance.env())
    try:
        need_docker(host)
        compose.clear_dropped(profiles)
        runs = compose.nora_runs
        if runs:
            need_safe_docker(host, profiles)
    except HostError as exc:
        raise HostError(f"the files are changed, and nothing else yet: {exc}\n"
                        f"Then run: nora up{instance.named}") from None
    if not runs:
        say(f"She does not run now. Start her: nora up{instance.named}")
        return 0
    take_up(instance, host, compose, made=True)
    return 0


def mismatches(env: EnvFile, settings: Settings) -> list[str]:
    """Where the containers that are chosen and what config.toml switches on do not agree."""
    profiles, found = profiles_of(env), []
    for name in PLATFORMS:
        on = settings.platform_on(name)
        if on and name not in profiles:
            found.append(f"{name} is on in config.toml and not in COMPOSE_PROFILES, so Nora waits "
                         "for a bridge that is not there")
        if name in profiles and not on:
            found.append(f"{name} is in COMPOSE_PROFILES and not on in config.toml, so its bridge "
                         "runs and nobody listens to it")
        if on and settings.get(f"platforms.{name}.account_key") != env.get(account_key(name)):
            found.append(f"[platforms.{name}] account_key and {account_key(name)} differ, so "
                         "Nora and its bridge do not know each other")
    if (PORTAL in profiles) != (settings.get("api.public.enabled") is True):
        found.append("the web app is on in only one of COMPOSE_PROFILES and [api.public] of "
                     "config.toml")
    return found
