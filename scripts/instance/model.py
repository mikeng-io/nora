"""One added agent as a Compose model: the release's own, rendered once more for its project.

It has no second definition of any service. What differs is written here: the names, the networks,
its own files and addresses, and that the shared servers are not part of it."""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .docker import docker, inspect, labelled, named, server
from .record import LABEL, TOLD, Agent, Installation, RefusedError

#: What an added agent runs, besides the bridges chosen for it.
CORE = ("nora", "public-door", "portal", "portal-relay", "kratos")
ISSUER = ("hydra", "portal-issuer")
MIGRATIONS = ("kratos-migrate",)
#: What only an earlier release has, run and migrated where it is brought to such a one again.
EARLIER, EARLIER_MIGRATIONS = ("keto",), ("keto-migrate",)
_ORY = ("kratos", "hydra", *MIGRATIONS, "hydra-migrate", *EARLIER, *EARLIER_MIGRATIONS)
#: Its networks. True: nothing on it has a way out.
OWN = {"nora": False, "ory": True, "ory-issuer": True, "portal": True, "portal-front": False}
#: The one of `EARLIER`, with no way out either.
EARLIER_NETWORK = "keto-read"
#: One for each shared part, with that part's service of the installation and who calls it. Ory
#: reaches PostgreSQL apart from the others, so that no bridge meets an identity service.
SHARED = {
    "db": ("db", ("nora", "public-door", "bridges", "bridge-projection")),
    "db-ory": ("db", _ORY),
    "files": ("rustfs", ("nora", "public-door")),
    "embedder": ("embedder", ("nora", "public-door")),
    "face-recogniser": ("face-recogniser", ("nora", "public-door")),
    "speech": ("stt", ("nora",)),
    "reader": ("firecrawl-relay", ("nora",)),
}
#: Slot order for `/28` subnets inside an agent's `/24`. `None` holds the retired `queue` slot so
#: later shared networks keep their original subnets on existing added agents.
_NETWORK_SLOTS: tuple[str | None, ...] = (
    "nora", "ory", EARLIER_NETWORK, "ory-issuer", "portal", "portal-front",
    "db", "db-ory", None, "files", "embedder", "face-recogniser", "speech", "reader",
)
#: Where a listener that asks for no credential binds: a name it has on its own network alone.
_INSIDE = {
    "kratos": ("ory", "kratos-admin", "SERVE_ADMIN_HOST", "4434"),
    "hydra": ("ory-issuer", "hydra-admin", "SERVE_ADMIN_HOST", "4445"),
}
#: Which process's login each service uses (nora/infra/sql/process_logins.py).
_LOGIN = {"nora": "MAIN", "public-door": "DOOR"}
_RANGE = ipaddress.ip_network("10.213.0.0/16")
_PROJECTION = "bridge-projection"


def bridges(agent: Agent) -> list[str]:
    return [f"{platform}-bridge" for platform in agent.platforms]


def services(agent: Agent) -> list[str]:
    """Every service of the agent that keeps running."""
    return [*CORE, *(ISSUER if agent.secure else ()),
            *((*bridges(agent), _PROJECTION) if agent.platforms else ())]


def migrations(agent: Agent, *, earlier: bool) -> list[str]:
    """Each Ory service's part of the migrations, run with the login that owns its database."""
    return [*MIGRATIONS, *(EARLIER_MIGRATIONS if earlier else ()),
            *(("hydra-migrate",) if agent.secure else ())]


def has_earlier(release: dict[str, Any]) -> bool:
    """Whether the release is one that still carries `EARLIER`."""
    return set(EARLIER) <= release.get("x-nora-ory", {}).get("services", {}).keys()


def network(agent: Agent, name: str) -> str:
    return f"{agent.project}-{name}"


def free_subnet(taken: Iterable[str]) -> str:
    """A /24 that no agent has and no network of this Docker touches. Docker's own ranges give out
    after about thirty networks."""
    used = [ipaddress.ip_network(one) for one in taken]
    for name_of in [inspect("network", *named("network"))]:
        used += [ipaddress.ip_network(part["Subnet"]) for one in name_of
                 for part in (one["IPAM"].get("Config") or []) if "." in part.get("Subnet", "")]
    for candidate in _RANGE.subnets(new_prefix=24):
        if not any(candidate.overlaps(one) for one in used if one.version == 4):
            return str(candidate)
    raise RefusedError(f"no part of {_RANGE} is free for another agent's networks")


def make_networks(agent: Agent, *, earlier: bool) -> None:
    """Make the agent's networks and bring each shared server to the one it is met on. `earlier`:
    for a release that `has_earlier`."""
    subnets = list(ipaddress.ip_network(agent.subnet).subnets(new_prefix=28))
    here = set(labelled("network", f"{LABEL}={agent.project}"))
    for index, name in enumerate(_NETWORK_SLOTS):
        if name is None or (name == EARLIER_NETWORK and not earlier):
            continue
        wanted = network(agent, name)
        shared = SHARED.get(name)
        part = server(agent.home.project, shared[0]) if shared else None
        if shared and part is None:
            continue
        if wanted not in here:
            isolated = ("--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated")
            docker("network", "create", "--label", f"{LABEL}={agent.project}", "--subnet",
                   str(subnets[index]), *(("--internal",) if shared or OWN.get(name, True) else ()),
                   *(isolated if name == "portal" else ()), wanted, step=f"make network {name}")
        if part is not None and shared is not None:
            _join(part, wanted, shared[0])


def _join(container: str, wanted: str, alias: str) -> None:
    [found] = inspect("container", container)
    if wanted not in found["NetworkSettings"]["Networks"]:
        docker("network", "connect", "--alias", alias, wanted, container, step=f"join {alias}")


def remove_networks(agent: Agent) -> None:
    """Take the shared servers off the agent's networks and remove those that carry its name."""
    _remove(*labelled("network", f"{LABEL}={agent.project}"))


def remove_earlier_network(agent: Agent) -> None:
    """Give back the addresses that an earlier release's part had."""
    if EARLIER_NETWORK in present(agent):
        _remove(network(agent, EARLIER_NETWORK))


def _remove(*names: str) -> None:
    for found in inspect("network", *names):
        for container in found.get("Containers") or {}:
            docker("network", "disconnect", found["Id"], container, step="leave a network")
        docker("network", "rm", found["Id"], step="remove a network")


def present(agent: Agent) -> set[str]:
    """The networks the agent has now. A shared part that does not run has none."""
    return {name.removeprefix(f"{agent.project}-")
            for name in labelled("network", f"{LABEL}={agent.project}")}


def released(home: Installation) -> dict[str, Any]:
    """The release's model as it is written, with every variable still in it."""
    environment = {"NORA_RUNTIME_ROOT": str(home.root)}
    return json.loads(docker(
        "compose", "-p", home.project, "-f", str(home.compose), "config", "--no-interpolate",
        "--no-env-resolution", "--no-path-resolution", "--format", "json",
        step="read the release", env=environment))


def _whole(release: dict[str, Any], agent: Agent) -> dict[str, Any]:
    """The release's services with its parts laid over them, as its wrapper does for the first."""
    parts = ["x-nora-ory", "x-nora-portal",
             *(("x-nora-issuer", "x-nora-portal-issuer") if agent.secure else ())]
    if missing := [part for part in parts if part not in release]:
        raise RefusedError(f"this release has no {', '.join(missing)}; no agent can be added to it")
    found, configs = copy.deepcopy(release["services"]), {}
    for part in parts:
        for name, over in copy.deepcopy(release[part])["services"].items():
            base = found.setdefault(name, {})
            over["environment"] = {**_mapped(base.get("environment")),
                                   **_mapped(over.get("environment"))}
            # As Compose does it: a list of these grows, everything else is replaced.
            over["volumes"] = [*base.get("volumes", []), *over.get("volumes", [])]
            base.update(over)
        configs.update(release[part].get("configs", {}))
    return {"services": found, "configs": configs}


def _mapped(environment: Any) -> dict[str, Any]:
    if isinstance(environment, list):
        return dict(one.split("=", 1) for one in environment)
    return dict(environment or {})


def render(release: dict[str, Any], agent: Agent, *, networks: set[str],
           named: dict[str, set[str]], settings: str = "") -> dict[str, Any]:
    """The agent's whole model. It holds no secret: each is named and stands in the agent's file.
    `settings` tells one state of its files from another, for Compose looks at no file's words, nor
    at those it writes itself."""
    whole = _whole(release, agent)
    earlier = has_earlier(release)
    running = [*services(agent), *(EARLIER if earlier else ())]
    wanted = [*running, *migrations(agent, earlier=earlier)]
    made: dict[str, Any] = {}
    for name in wanted:
        service = made[name] = whole["services"][name]
        service.pop("build", None)
        service.pop("depends_on", None)
        service["networks"] = _networks(agent, name, networks, earlier=earlier)
        service["environment"] = _environment(agent, name, _mapped(service.get("environment")))
        service["environment"].update({key: f"${{{key}:-}}" for key in named.get(name, ())})
        if name in running:
            service["container_name"] = f"{agent.project}-{name}"
        else:
            service["profiles"] = ["once"]
        if "volumes" in service:
            service["volumes"] = _volumes(agent, name, service["volumes"])
        service["labels"] = {LABEL: agent.project}
        if any(one.endswith("/app/config.toml:ro") for one in service.get("volumes", [])):
            service["labels"]["io.nora.settings"] = settings
        if written := [whole["configs"][one["source"]] for one in service.get("configs", [])]:
            words = json.dumps(written, sort_keys=True).encode()
            service["labels"]["io.nora.files"] = hashlib.sha256(words).hexdigest()[:16]
        service.pop("ports", None)
        _bind_inside(name, service)
    made["portal-relay"]["ports"] = [f"127.0.0.1:{agent.port}:8080"]
    made["nora"]["ports"] = [f"127.0.0.1:{agent.metrics_port}:9100"]
    configs = {name: config for name, config in whole["configs"].items() if any(
        one["source"] == name for service in made.values() for one in service.get("configs", []))}
    used = {part for service in made.values() for part in service["networks"]}
    return {
        "name": agent.project, "services": made, "configs": configs,
        "networks": {part: {"external": True, "name": network(agent, part)}
                     for part in sorted(used)},
        "volumes": {"bridge-projection": {"labels": {LABEL: agent.project}}} if agent.platforms
        else {},
    }


def _networks(agent: Agent, name: str, present: set[str], *, earlier: bool) -> dict[str, Any]:
    own = {
        "nora": ["nora", "ory", *(["ory-issuer"] if agent.secure else [])],
        "public-door": ["nora", "ory", "portal", *(["ory-issuer"] if agent.secure else [])],
        "portal": ["portal"], "portal-relay": ["portal", "portal-front"],
        "portal-issuer": ["portal", "ory-issuer"], "kratos": ["ory"],
        "keto": ["ory", EARLIER_NETWORK], "hydra": ["ory-issuer"],
        "kratos-migrate": [], "keto-migrate": [], "hydra-migrate": [],
        _PROJECTION: ["nora", *([EARLIER_NETWORK] if earlier else [])],
    }.get(name, ["nora"])
    callers = {name, "bridges"} if name in bridges(agent) else {name}
    met = [part for part, (_, those) in SHARED.items() if part in present and callers & set(those)]
    found: dict[str, Any] = {part: {} for part in [*own, *met]}
    if name in _INSIDE:
        found[_INSIDE[name][0]] = {"aliases": [_INSIDE[name][1]]}
    if name == "keto":
        found["ory"] = {"aliases": ["keto-write"]}  # its own file binds the write side to it
    return found


def _bind_inside(name: str, service: dict[str, Any]) -> None:
    if name not in _INSIDE:
        return
    _, alias, variable, port = _INSIDE[name]
    service["environment"][variable] = alias
    service["healthcheck"]["test"] = [
        word.replace(f"127.0.0.1:{port}", f"{alias}:{port}")
        for word in service["healthcheck"]["test"]]


def _environment(agent: Agent, name: str, given: dict[str, Any]) -> dict[str, Any]:
    made = {key: value for key, value in given.items() if not key.startswith("RUSTFS_ROOT_")}
    login = _LOGIN.get(name) or (
        name.replace("-", "_").upper() if name in bridges(agent) else None)
    if login:
        made["DATABASE_URL"] = f"${{NORA_{login}_DATABASE_URL:?}}"
    if name == _PROJECTION:
        made["NORA_ACCESS_DATABASE_URL"] = "${NORA_ACCESS_DATABASE_URL:?}"
        made.pop("DATABASE_URL", None)
    if name == "kratos":
        made.update(_passkeys(agent.address))
    if name == "hydra":
        page = f"{agent.address}/sign-in/issuer/"
        made.update(URLS_SELF_ISSUER=agent.address, URLS_LOGIN=page + "login",
                    URLS_CONSENT=page + "consent", URLS_ERROR=page + "error",
                    URLS_DEVICE_VERIFICATION=page + "code", URLS_DEVICE_SUCCESS=page + "approved",
                    WEBFINGER_OIDC_DISCOVERY_CLIENT_REGISTRATION_URL=(
                        f"{agent.address}/oauth2/register"))
    # Read by OpenTelemetry in every language: each line, span and count says whose it is.
    made["OTEL_RESOURCE_ATTRIBUTES"] = f"service.namespace={agent.name}"
    return made


def _passkeys(address: str) -> dict[str, str]:
    prefix = "SELFSERVICE_METHODS_PASSKEY_"
    return {prefix + "ENABLED": "true", prefix + "CONFIG_RP_DISPLAY_NAME": "Nora",
            prefix + "CONFIG_RP_ID": urlsplit(address).hostname or "",
            prefix + "CONFIG_RP_ORIGINS": json.dumps([address])}


def _volumes(agent: Agent, name: str, given: list[Any]) -> list[str]:
    """The agent's own files where the release names the first one's."""
    found = []
    for mount in given:
        if isinstance(mount, dict):
            only = ":ro" if mount.get("read_only") else ""
            mount = f"{mount['source']}:{mount['target']}{only}"
        split = re.fullmatch(r"(\$\{[^}]*(?:\{[^}]*\})?[^}]*\}[^:]*|[^:]+):(.+)", mount)
        if split is None:
            raise RefusedError(f"{name} of this release mounts something that cannot be read")
        source, target = split.groups()
        if target.startswith(("/app/nora/doctrine", "/app/nora/prompts")):
            continue
        if source == "bridge-projection":
            found.append(mount)
            continue
        inside = re.sub(r"^\./|^\$\{NORA_RUNTIME_ROOT:\?\}/", "", source)
        inside = "data" if "NORA_DATA_HOST_ROOT" in source else inside
        if inside.startswith(("/", "$", "..")):
            raise RefusedError(f"{name} of this release mounts {source}, which no added agent has")
        found.append(f"{agent.folder / inside}:{target}")
    if name in ("nora", "public-door"):
        found.append(f"{seed_file(agent)}:/app/nora/doctrine/core/identity.md:ro")
    if name == "public-door":
        found.append(f"{agent.home.neighbours}:{TOLD}:ro")
    return found


def seed_file(agent: Agent) -> Path:
    return agent.folder / ".made" / "identity.md"
