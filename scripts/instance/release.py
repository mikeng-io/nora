"""Bring one added agent to the release the installation runs: check, migrate, replace, verify."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import files, model
from .docker import StepError, docker, inspect, labelled, server
from .postgres import Postgres
from .queue import Queue
from .record import LABEL, Agent, Installation, RefusedError, write_private

try:
    import secret_delivery as delivery
except ModuleNotFoundError:
    from scripts import secret_delivery as delivery

_READY_SECONDS = 300
#: Each Ory service's part of the migrations, run with the login that owns its database.
_CHECKS = {
    "nora": 'from nora.config import load; load(Path("/tmp/config.toml"), reads_settings=False)',
    "public-door": "from nora.app.public_door_process import public_door_process; "
                   'public_door_process(Path("/tmp/config.toml"), reads_settings=False)',
}


class Release:
    """The installed release, read once for all agents of one run."""

    def __init__(self, home: Installation) -> None:
        self.home, self.model = home, model.released(home)

    @property
    def image(self) -> str:
        return self.model["services"]["nora"]["image"]

    @property
    def redis_start(self) -> str:
        return self.model["services"]["redis"]["entrypoint"][-1]

    @property
    def called(self) -> str:
        """What tells one release from another: the images, for a build on this host has no name."""
        if self.home.manifest:
            return f"{self.home.manifest['version']} {self.home.manifest['commit']}"
        [found] = inspect("image", self.image)
        return f"built here {found['Id'][7:19]}"


def failed_before(agent: Agent, release: Release) -> bool:
    """Whether this release was tried on the agent and did not come up. It is not tried again by
    itself, as for the first agent: what it left has to be looked at."""
    marker = agent.folder / ".made" / "failed.json"
    return marker.exists() and json.loads(marker.read_text()).get("release") == release.called


def bring_up(agent: Agent, release: Release) -> None:
    """Every step looks first or may be done twice, so a second run goes on after a stop."""
    made = agent.folder / ".made"
    log = agent.home.control / "failed"
    files.write_seed(agent, release.image)
    files.let_nora_read(agent, release.image)
    if not Queue(agent.home).shared():
        raise RefusedError("Redis takes no other agent's users: `nora instance prepare` repairs it")
    model.make_networks(agent)
    Postgres(agent.home).close_all()  # a database made or restored since lets everybody in
    kept = files.secrets_of(agent)
    Queue(agent.home).allow(agent, {
        role: kept[f"NORA_REDIS_{role.upper()}_PASSWORD"]
        for role in ("producer", "consumer", "inspector")}, release.redis_start)
    rendered = model.render(release.model, agent, networks=model.present(agent),
                            named=_named_credentials(agent), settings=_state_of_files(agent))
    write_private(made / "compose.json", json.dumps(rendered, indent=1))
    prefix = ["compose", "-p", agent.project, "--project-directory", str(agent.folder),
              "--env-file", str(made / "compose.env"), "-f", str(made / "compose.json")]
    write_private(made / "compose.env", "".join(
        f"{name}='{value}'\n" for name, value in sorted(_plain(_credentials(agent)).items())))
    if agent.home.manifest:
        docker(*prefix, "pull", "--policy", "missing", step="fetch the release", log=log,
               within=1800)
    _check(agent, prefix, release, log)
    write_private(made / "failed.json", json.dumps({"release": release.called}))
    _migrate(agent, prefix, release, log)
    running = model.services(agent)
    clear_unstarted(agent.project, running)
    docker(*prefix, "up", "-d", "--no-build", "--pull", "never", "--remove-orphans", "--wait",
           "--wait-timeout", str(_READY_SECONDS), *running, step="start", log=log,
           within=_READY_SECONDS + 120)
    _verifier().verify_services(
        agent.project, {name: rendered["services"][name]["image"] for name in running}, settle=3)
    write_private(made / "release.json", json.dumps({"release": release.called}))
    (made / "failed.json").unlink()


def _state_of_files(agent: Agent) -> str:
    """Changes with what a process reads only as it starts."""
    read = (agent.folder / "config.toml").read_text()
    return hashlib.sha256((read + model.seed_file(agent).read_text()).encode()).hexdigest()[:16]


def _credentials(agent: Agent) -> dict[str, str]:
    """The agent's own files, and nothing of the caller's environment, which is another agent's."""
    return delivery.source(agent.folder, {})


def _plain(values: dict[str, str]) -> dict[str, str]:
    if wrong := sorted(name for name, value in values.items() if set(value) & set("\n\r'")):
        raise RefusedError(f"Compose cannot carry the value of {', '.join(wrong)}")
    return values


def _named_credentials(agent: Agent) -> dict[str, set[str]]:
    """Which credentials the agent's settings name for Nora and for her public door."""
    config = tomllib.loads((agent.folder / "config.toml").read_text())
    known = _credentials(agent)
    return {"nora": delivery.service_references(config)["nora"] & set(known),
            "public-door": set(delivery.public_door_credentials(config, known))}


def _check(agent: Agent, prefix: list[str], release: Release, log: Path) -> None:
    """The release's own word on the agent's settings, before anything of the agent is touched."""
    resolved = json.loads(docker(*prefix, "config", "--format", "json", step="read the settings",
                                 log=log))
    for service, check in _CHECKS.items():
        environment = resolved["services"][service]["environment"]
        files.in_image(
            release.image, "-c", f"from pathlib import Path; {check}", step=f"check {service}",
            options=("-v", f"{agent.folder / 'config.toml'}:/tmp/config.toml:ro",
                     "-v", f"{agent.folder / 'policy.toml'}:/tmp/policy.toml:ro",
                     "-v", f"{agent.folder / 'identity.toml'}:/tmp/identity.toml:ro"),
            env={name: str(value or "") for name, value in environment.items()}, log=log)


def _migrate(agent: Agent, prefix: list[str], release: Release, log: Path) -> None:
    owner = files.secrets_of(agent)["NORA_OWNER_DATABASE_URL"]
    migrate(release.image, owner, network=model.network(agent, "db"),
            config=agent.folder / "config.toml", log=log)
    Postgres(agent.home).let_the_reader_read(agent)
    for service in (*model.MIGRATIONS, *(("hydra-migrate",) if agent.secure else ())):
        docker(*prefix, "run", "--rm", "-T", "--no-deps", service, step=service, log=log)


def migrate(image: str, owner: str, *, network: str, config: Path, log: Path) -> None:
    """Bring Nora's schema to `image` as the login that owns it, which no process of hers uses."""
    nora_at_database(image, owner, "migrate", network=network, config=config, log=log,
                     step="migrate the database")


def nora_at_database(image: str, address: str, *words: str, network: str, config: Path, step: str,
                     log: Path) -> str:
    """One of Nora's own commands, once, with a login that no process of hers has."""
    return files.in_image(image, "-m", "nora", "--config", "/app/config.toml", *words, step=step,
                          env={"DATABASE_URL": address}, log=log,
                          options=("--network", network, "-v", f"{config}:/app/config.toml:ro"))


def clear_unstarted(project: str, services: Iterable[str]) -> None:
    """Remove what a killed run of Compose had made and not started."""
    _verifier().clear_unstarted(project, set(services))


def _verifier() -> Any:
    """`verify-deploy.py` beside this program, as the release wrapper uses it."""
    path = Path(__file__).resolve().parents[1] / "verify-deploy.py"
    spec = importlib.util.spec_from_file_location("verify_deploy", path)
    if spec is None or spec.loader is None:
        raise StepError("the program that verifies a release is missing")
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)
    found._docker = lambda *words: docker(*words, step="look at the containers")
    return found


def stop(agent: Agent) -> None:
    """Remove the containers and networks. What the agent holds stays, and its volume."""
    if containers := labelled("container", f"{LABEL}={agent.project}"):
        docker("rm", "-fv", *containers, step="stop")
    model.remove_networks(agent)


def state(agent: Agent) -> str:
    """How the agent stands by what runs, in a few words."""
    rows = inspect("container", *labelled("container", f"{LABEL}={agent.project}"))
    wanted = set(model.services(agent))
    health = {one["Config"]["Labels"].get("com.docker.compose.service"):
              (one["State"].get("Health") or {"Status": "healthy"})["Status"]
              for one in rows if one["State"]["Running"]}
    if agent.step != "up":
        return f"unfinished after «{agent.step}»; run the same command again"
    if not rows:
        return "stopped" if agent.wanted == "stopped" else "NOT RUNNING"
    if missing := sorted(one for one in wanted if health.get(one) not in ("healthy", "starting")):
        return f"NOT WELL: {', '.join(missing)}"
    if starting := sorted(name for name in wanted if health[name] == "starting"):
        return f"starting: {', '.join(starting)}"
    # Compose keeps an endpoint while a container lives, and one made anew by hand has none.
    if away := [part for part in sorted(model.present(agent) & set(model.SHARED))
                if not _met(agent, part)]:
        return f"CUT OFF from {', '.join(away)}: `nora instance up {agent.name}` joins them again"
    return "well"


def _met(agent: Agent, part: str) -> bool:
    found = server(agent.home.project, model.SHARED[part][0])
    if found is None:
        return False
    [one] = inspect("container", found)
    return model.network(agent, part) in one["NetworkSettings"]["Networks"]


def runs(agent: Agent) -> str:
    """The release it was last brought to, by its own receipt."""
    path = agent.folder / ".made" / "release.json"
    return json.loads(path.read_text())["release"] if path.exists() else "none"
