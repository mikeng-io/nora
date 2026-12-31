"""How the commands ask Docker, and the ports of this computer, for anything."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

import yaml

from .files import Instance
from .names import HEALTH_PORT, HostError

ENGINE, COMPOSE = (24, 0, 0), (2, 23, 1)
#: Before it, a neighbour on the same network can reach a port published on 127.0.0.1.
SAFE_ENGINE = (28, 0, 0)
_NAMED = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")


@dataclass(frozen=True)
class Ended:
    """How a program ended, with what it wrote where that was kept."""

    code: int
    out: str = ""
    err: str = ""

    @property
    def why(self) -> str:
        """The last line of what it complained of."""
        lines = [line.strip() for line in self.err.splitlines() if line.strip()]
        return lines[-1] if lines else f"it ended with {self.code}"


class Host:
    """This computer: its programs, its own ports and its clock."""

    def run(self, command: Sequence[str], *, env: Mapping[str, str] | None = None,
            cwd: Path | None = None, keep: bool = False, into: IO[Any] | None = None) -> Ended:
        """Run a program. Its output is shown, or with `keep` returned, or written `into`."""
        try:
            done = subprocess.run(  # noqa: S603 -- `docker` with words made here, and no shell
                command, env=env, cwd=cwd, text=True, check=False,
                stdin=subprocess.DEVNULL if keep or into else None,
                stdout=into or (subprocess.PIPE if keep else None),
                stderr=subprocess.PIPE if keep or into else None)
        except OSError as exc:
            raise HostError(f"{command[0]} cannot be run ({exc.strerror})") from None
        return Ended(done.returncode, done.stdout or "", done.stderr or "")

    def has(self, program: str) -> bool:
        return shutil.which(program) is not None

    def status(self, url: str) -> int | None:
        """What answers at an address of this computer; None where nothing does."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=5) as answer:
                return int(answer.status)
        except urllib.error.HTTPError as exc:
            return exc.code
        except (OSError, ValueError):
            return None

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)


def version_of(text: str) -> tuple[int, ...] | None:
    """The three numbers of a version, however it is dressed."""
    found = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(part or 0) for part in found.groups()) if found else None


@dataclass(frozen=True)
class Versions:
    """What Docker says of itself. None: the program is not there, or its service is away."""

    engine: tuple[int, ...] | None
    compose: tuple[int, ...] | None

    @classmethod
    def ask(cls, host: Host) -> Versions:
        if not host.has("docker"):
            return cls(None, None)
        engine = host.run(["docker", "version", "--format", "{{.Server.Version}}"], keep=True)
        compose = host.run(["docker", "compose", "version", "--short"], keep=True)
        return cls(version_of(engine.out) if engine.code == 0 else None,
                   version_of(compose.out) if compose.code == 0 else None)

    @property
    def wrong(self) -> tuple[str, ...]:
        """What keeps Nora from running at all."""
        found = []
        if self.engine is None:
            found.append("Docker does not answer. Install it (https://docs.docker.com/get-docker), "
                         "or start it, and see that you may use it.")
        elif self.engine < ENGINE:
            found.append(f"Docker Engine {_dotted(self.engine)} is too old: it takes "
                         f"{_dotted(ENGINE)}.")
        if self.compose is None:
            found.append("Docker Compose is missing: it takes the plugin `docker compose`, "
                         f"{_dotted(COMPOSE)} or later.")
        elif self.compose < COMPOSE:
            found.append(f"Docker Compose {_dotted(self.compose)} is too old: it takes "
                         f"{_dotted(COMPOSE)}.")
        return tuple(found)


def _dotted(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def need_docker(host: Host) -> Versions:
    versions = Versions.ask(host)
    if versions.wrong:
        raise HostError("\n".join(versions.wrong))
    return versions


class Compose:
    """Docker Compose for one instance, told by the files in its folder alone."""

    def __init__(self, host: Host, instance: Instance) -> None:
        self._host, self._instance = host, instance
        self._written = instance.compose.read_text(encoding="utf-8")

    def _begin(self) -> list[str]:
        here = self._instance
        found = ["docker", "compose", "--project-directory", str(here.folder),
                 "--env-file", str(here.env_file), "-f", str(here.compose)]
        return [*found, "-f", str(here.override)] if here.override.is_file() else found

    def _env(self) -> dict[str, str]:
        """This shell's variables, but for those that would count before the folder's `.env`."""
        named = {*_NAMED.findall(self._written), *self._instance.env().values}
        return {name: value for name, value in os.environ.items()
                if name not in named and not name.startswith("COMPOSE_")}

    def ask(self, *words: str) -> Ended:
        """Run it and keep what it says."""
        return self._host.run([*self._begin(), *words], env=self._env(),
                              cwd=self._instance.folder, keep=True)

    def show(self, *words: str) -> int:
        """Run it in front of whoever is there."""
        return self._host.run([*self._begin(), *words], env=self._env(),
                              cwd=self._instance.folder).code

    def do(self, what: str, *words: str) -> None:
        """Run a step that has to succeed."""
        if code := self.show(*words):
            raise HostError(f"{what} did not work (docker compose ended with {code}); "
                            f"what it said is above. More: nora logs{self._instance.named}")

    def save(self, stream: IO[Any], *words: str) -> Ended:
        return self._host.run([*self._begin(), *words], env=self._env(),
                              cwd=self._instance.folder, into=stream)

    def once(self, *words: str) -> tuple[str, ...]:
        """A command of Nora's in a container of its own, which starts nothing beside it."""
        return ("run", "--rm", "--no-deps", "-T", "nora", *words)

    @property
    def running(self) -> bool:
        """Whether Nora runs, or is started again and again; raises where Docker cannot say."""
        return self._there("--status", "running", "--status", "restarting")

    @property
    def made(self) -> bool:
        """Whether she has a container at all, which keeps the settings files it began with."""
        return self._there("--all")

    def _there(self, *which: str) -> bool:
        found = self.ask("ps", *which, "-q", "nora")
        if found.code:
            raise HostError(f"Docker does not say whether she runs: {found.why}")
        return bool(found.out.strip())

    @property
    def services(self) -> Mapping[str, Mapping[str, Any]]:
        try:
            model = yaml.safe_load(self._written)
            return dict(model["services"])
        except (yaml.YAMLError, KeyError, TypeError):
            raise HostError(f"{self._instance.compose} is no Compose file") from None

    def of(self, profiles: Sequence[str]) -> tuple[str, ...]:
        """The services that run with these profiles."""
        return tuple(name for name, one in self.services.items()
                     if not one.get("profiles") or set(one["profiles"]) & set(profiles))

    def lasting(self, profiles: Sequence[str]) -> tuple[str, ...]:
        """Those of them that are to run on. The others do one thing and end."""
        return tuple(name for name in self.of(profiles) if "restart" in self.services[name])

    def readers(self, profiles: Sequence[str]) -> tuple[str, ...]:
        """Those of them that read config.toml, which they do once, at their start."""
        return tuple(name for name in self.of(profiles)
                     if any(isinstance(mount, dict) and mount.get("target") == "/app/config.toml"
                            for mount in self.services[name].get("volumes", ())))


def health_url(values: Mapping[str, str]) -> str:
    return f"http://127.0.0.1:{values.get('NORA_HEALTH_PORT') or HEALTH_PORT}/health"
