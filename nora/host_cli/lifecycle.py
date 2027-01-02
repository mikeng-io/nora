"""Starting, stopping, watching and updating an instance."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .credentials import REQUIRED
from .docker import Compose, Host, health_url, need_docker, need_safe_docker
from .files import SETTINGS_FILES, EnvFile, Instance, backups_home, compose_template, write
from .names import PORTAL, PORTAL_PORT, HostError, checked_tag
from .settings import MASTER_KEY, Settings

_READY_SECONDS, _LOOK_SECONDS = 300, 3
#: Nora's own command, in the container where she runs.
NORA = ("nora", "/app/.venv/bin/python", "-m", "nora")
#: What `nora setup` says where the first person is in already.
SOMEBODY = "somebody looks after this Nora already"
#: Tells the public half of the key that is in the volume, as `nora auth master-key` prints it.
PUBLIC_HALF = """\
import base64, sys
from cryptography.hazmat.primitives.serialization import load_pem_private_key
key = load_pem_private_key(open(sys.argv[1], "rb").read(), None).public_key()
print("public_key", base64.b64encode(key.public_bytes_raw()).decode())
"""


def say(text: str) -> None:
    print(text, flush=True)


def profiles_of(env: EnvFile) -> tuple[str, ...]:
    return tuple(word.strip() for word in env.get("COMPOSE_PROFILES").split(",") if word.strip())


def up(instance: Instance, host: Host, *, pull: bool = False, migrate: bool = True) -> int:
    """Bring everything up in the order it needs, and say when she answers."""
    env = instance.opened().env()
    if empty := [name for name in REQUIRED if not env.get(name)]:
        raise HostError(f".env has no value for {', '.join(empty)}. "
                        f"Run: nora doctor{instance.named}")
    need_safe_docker(host, profiles_of(env))
    compose = Compose(host, instance)
    if pull:
        compose.do("Fetching the images", "pull")
    made = compose.made
    say("Starting the database …")
    compose.do("Starting the database", "up", "-d", "--wait", "db")
    if migrate:
        compose.do("Bringing the database up to date", *compose.once("migrate"))
    _settle(instance, compose)
    take_up(instance, host, compose, made=made)
    if PORTAL in profiles_of(env):
        _set_up_link(instance, compose, Settings.read(instance.config))
    return 0


def _settle(instance: Instance, compose: Compose) -> None:
    """Take the declared settings out of config.toml, and give her a master key."""
    settings = Settings.read(instance.config)
    if moving := settings.for_the_database:
        compose.do("Moving settings into the database", *compose.once("settings", "import"))
        settings.take_out(moving)
        settings.write(instance.config)
        say(f"These settings are in the database from now on: {', '.join(moving)}.")
    if settings.get("custody") is None:
        name = instance.env().get("COMPOSE_PROJECT_NAME") or instance.new_project()
        settings.add_custody(name, _master_key(compose))
        settings.write(instance.config)
        say("Made the master key that seals what is given to her in the web app. Keep a copy of it "
            "apart from the backups:\n"
            f"  cd {instance.folder} && docker compose cp nora:{MASTER_KEY} <a safe place>")


def _master_key(compose: Compose) -> str:
    """Its public half. One that is there already is never replaced, and is read instead."""
    made = compose.ask(*compose.once("auth", "master-key", MASTER_KEY))
    if made.code:
        kept = compose.ask("run", "--rm", "--no-deps", "-T", "--entrypoint",
                           "/app/.venv/bin/python", "nora", "-c", PUBLIC_HALF, MASTER_KEY)
        if kept.code:
            raise HostError(f"the master key was not made: {made.why}")
        made = kept
    for line in made.out.splitlines():
        if line.startswith("public_key "):
            return line.removeprefix("public_key ").strip()
    raise HostError("the master key was made, and Nora did not tell its public half")


def take_up(instance: Instance, host: Host, compose: Compose, *, made: bool) -> None:
    """Start what is chosen and nothing else, and wait. A container sees a changed settings file
    only once it is made anew, so where one was `made` with others each reader of them is."""
    env = instance.env()
    compose.clear_dropped(profiles_of(env))
    say("Starting Nora and what runs beside her …")
    now = _digest(instance)
    if made and not settings_are_taken_up(instance):
        compose.do("Taking up the changed settings", "up", "-d", "--force-recreate",
                   *compose.readers(profiles_of(env)))
    compose.do("Starting the services", "up", "-d")
    write(_applied(instance), now + "\n", mode=0o600)
    ready(host, env, instance, compose)


def _applied(instance: Instance) -> Path:
    return instance.folder / ".applied"


def settings_are_taken_up(instance: Instance) -> bool | None:
    """Whether the settings files are those that the containers were last started with; None where
    no start got that far, or one of them cannot be read."""
    try:
        return _applied(instance).read_text(encoding="utf-8").strip() == _digest(instance)
    except OSError:
        return None


def _digest(instance: Instance) -> str:
    found = hashlib.sha256()
    for name in SETTINGS_FILES:
        found.update(hashlib.sha256((instance.folder / name).read_bytes()).digest())
    return found.hexdigest()


def ready(host: Host, env: EnvFile, instance: Instance, compose: Compose) -> None:
    """Wait until she, and the web app where there is one, answers on this computer."""
    health = health_url(env.values)
    say("Waiting until she answers …")
    _until(host, health, lambda status: status == 200, "Nora", instance,
           lambda: _keeps_ending(compose))
    say(f"Nora answers at {health}")
    if PORTAL in profiles_of(env):
        port = env.get("NORA_PORTAL_PORT") or PORTAL_PORT
        # The web app passes this on to her public door, which has to be ready for it.
        _until(host, f"http://127.0.0.1:{port}/v1/contract", lambda status: status < 500,
               "the web app", instance)
        say(f"The web app answers on port {port} of this computer")


def _keeps_ending(compose: Compose) -> str:
    """The last words of a Nora that ends as often as Docker starts her; else empty."""
    again = compose.ask("ps", "--status", "restarting", "-q", "nora")
    if again.code or not again.out.strip():
        return ""
    return compose.ask("logs", "--no-log-prefix", "--tail", "3", "nora").out.strip()


def _until(host: Host, url: str, enough: Callable[[int], bool], who: str, instance: Instance,
           ended: Callable[[], str] = str) -> None:
    status = None
    for _ in range(_READY_SECONDS // _LOOK_SECONDS):
        status = host.status(url)
        if status is not None and enough(status):
            return
        if last := ended():
            raise HostError(f"{who} ends right after her start. Her last words:\n{last}")
        host.wait(_LOOK_SECONDS)
    last = "nothing answered" if status is None else f"the last answer was {status}"
    raise HostError(f"{who} was started and is not well after {_READY_SECONDS // 60} minutes: "
                    f"{last} at {url}. Look at: nora logs{instance.named}")


def _set_up_link(instance: Instance, compose: Compose, settings: Settings) -> None:
    """Print the link for the first person, while there is none."""
    asked = compose.ask("exec", "-T", *NORA, "setup")
    if asked.code == 0 and (link := asked.out.strip()):
        say(f"\nOpen this once, to become the one who looks after her:\n\n  {link}\n\n"
            "Whoever opens it first does, so give it to nobody. It works for a short time; "
            f"`nora up{instance.named}` prints another.")
        origin = str(settings.get("api.public.portal_origin") or "")
        if origin.startswith("https://"):
            say(f"{origin} has to lead to this computer first, by a tunnel or a proxy of yours.")
    elif SOMEBODY not in asked.err:
        raise HostError(f"she runs, and made no link for the first person: {asked.why}")


def down(instance: Instance, host: Host) -> int:
    """Stop and remove the containers. What she knows is in volumes, which stay."""
    instance.opened()
    need_docker(host)
    Compose(host, instance).do("Stopping", "--profile", "*", "down")
    say("Stopped. What she knows stays in Docker's volumes, and her settings in "
        f"{instance.folder}.")
    return 0


def status(instance: Instance, host: Host) -> int:
    """Show the containers, and whether she is well: 0 only when she is."""
    env = instance.opened().env()
    need_docker(host)
    compose = Compose(host, instance)
    if code := compose.show("ps", "--all"):
        return code
    if not compose.nora_runs:
        say(f"Nora does not run. Start her: nora up{instance.named}")
        return 1
    found = host.status(health_url(env.values))
    say({200: "Nora is well.", None: "Nora runs and does not answer yet."}.get(
        found, f"Nora runs and is not well: her health answers {found}."))
    return 0 if found == 200 else 1


def logs(instance: Instance, host: Host, *, service: str | None, follow: bool,
         tail: str | None) -> int:
    instance.opened()
    need_docker(host)
    compose = Compose(host, instance)
    if service is not None and service not in compose.services:
        raise HostError(f"there is no service {service}. There are "
                        f"{', '.join(compose.of(profiles_of(instance.env())))}.")
    return compose.show("logs", *(["--follow"] if follow else []),
                        *(["--tail", tail] if tail else []), *([service] if service else []))


def upgrade(instance: Instance, host: Host, *, tag: str | None) -> int:
    """Save what she knows, then take a release up. Nothing leads back past a changed database."""
    env = instance.opened().env()
    before = env.get("NORA_TAG") or "latest"
    after = checked_tag(tag or before)
    need_safe_docker(host, profiles_of(env))
    compose = Compose(host, instance)
    compose.do("Starting the database", "up", "-d", "--wait", "db")
    saved = back_up(instance, compose, env)
    say(f"Saved the database and the settings in {saved}")
    earlier, written = instance.compose.read_text(encoding="utf-8"), compose_template()
    variables = env.text
    try:
        env.set("NORA_TAG", after)
        env.write(instance.env_file)
        if written != earlier:
            write(instance.compose, written, mode=0o644)
            say("compose.yaml is the one of this `nora` now; the one before is saved too.")
        compose = Compose(host, instance)
        compose.do(f"Fetching {after}", "pull")
    except BaseException:  # Ctrl-C too: nothing runs differently yet, so the files go back
        write(instance.env_file, variables, mode=0o600)
        write(instance.compose, earlier, mode=0o644)
        raise
    try:
        compose.do("Bringing the database up to date", *compose.once("migrate"))
        take_up(instance, host, compose, made=compose.made)
    except HostError as exc:
        raise HostError(f"{exc}\n{before} was the release before. It may not start on a database "
                        f"that {after} has changed; the one saved is in {saved}, with the image "
                        "that ran in release.json.") from None
    say(f"Nora runs {after}.")
    return 0


def back_up(instance: Instance, compose: Compose, env: EnvFile) -> Path:
    """A whole copy of the database and the settings, in a folder that only its owner may open."""
    project = env.get("COMPOSE_PROJECT_NAME") or instance.new_project()
    folder = backups_home() / project / datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    before = os.umask(0o077)
    try:
        folder.mkdir(parents=True)
        unfinished = folder / "nora.sql.unfinished"
        with unfinished.open("wb") as stream:
            done = compose.save(stream, "exec", "-T", "db", "pg_dumpall", "-U", "nora")
        if done.code or not unfinished.stat().st_size:
            unfinished.unlink()
            raise HostError(f"the database was not saved, so nothing was changed: {done.why}")
        unfinished.rename(folder / "nora.sql")
        for name in (*SETTINGS_FILES, ".env", "compose.yaml", "compose.override.yaml"):
            if (source := instance.folder / name).is_file():
                shutil.copyfile(source, folder / name)
        # `latest` names another image after a pull, so what ran is written down by its digest.
        (folder / "release.json").write_text(json.dumps(
            {"tag": env.get("NORA_TAG") or "latest", "nora": compose.image}, indent=2) + "\n",
            encoding="utf-8")
    except OSError as exc:
        raise HostError(f"nothing was changed: {folder} cannot be written ({exc.strerror})"
                        ) from None
    finally:
        os.umask(before)
    return folder

