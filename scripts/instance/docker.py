"""The Docker of the host. What a command says when it fails may quote a secret, so it goes into a
file that the operator alone may read, and only the step is told."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .record import write_private

#: All a command is given of the caller's own environment: Compose prefers a variable there to the
#: agent's file, so another agent's credential could be taken for this one's.
_PASSED = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_CERT_PATH",
           "DOCKER_TLS_VERIFY", "XDG_RUNTIME_DIR", "TMPDIR")


class StepError(RuntimeError):
    """A step that did not work, by its name, and where its own words are."""


def docker(
    *words: str, step: str, given: str | None = None, env: Mapping[str, str] | None = None,
    log: Path | None = None, within: float = 600,
) -> str:
    """Run one Docker command and answer what it printed. `env` is for `-e NAME`, which keeps a
    value out of the list of processes."""
    passed = {name: os.environ[name] for name in _PASSED if name in os.environ}
    try:
        ran = subprocess.run(  # noqa: S603 -- a fixed program, no shell
            ["docker", *words], input=given if given is not None else "", text=True,  # noqa: S607
            capture_output=True, check=False, env={**passed, **(env or {})}, timeout=within)
    except subprocess.TimeoutExpired:
        raise StepError(f"{step}: no answer within {within:.0f} s") from None
    if ran.returncode:
        raise StepError(f"{step} failed{_kept(log, step, ran.stdout + ran.stderr)}")
    return ran.stdout


def _kept(log: Path | None, step: str, words: str) -> str:
    if log is None:
        return ""
    try:
        path = log / f"{step.replace(' ', '-')}.log"
        write_private(path, words)
    except OSError:
        return "; its own words could not be kept"
    return f"; what it said is in {path}"


def of_service(project: str, service: str) -> tuple[str, ...]:
    """What finds a service's own containers, and none that `compose run` made for one command."""
    return (f"label=com.docker.compose.project={project}",
            f"label=com.docker.compose.service={service}", "label=com.docker.compose.oneoff=False")


def server(project: str, service: str) -> str | None:
    """The running container of one of the installation's services, or None."""
    found = docker("ps", "-q", "--no-trunc", *(word for one in of_service(project, service)
                                               for word in ("--filter", one)),
                   step=f"find {service}").split()
    if len(found) > 1:
        raise StepError(f"more than one container is {service} of {project}")
    return found[0] if found else None


def inspect(kind: str, *names: str) -> list[dict[str, Any]]:
    if not names:
        return []
    return json.loads(docker(kind, "inspect", *names, step=f"read {kind}"))


def named(kind: str, *filters: str) -> list[str]:
    """The names of containers, networks or volumes."""
    words = {"container": ("ps", "-a", "--format", "{{.Names}}"),
             "network": ("network", "ls", "--format", "{{.Name}}"),
             "volume": ("volume", "ls", "--format", "{{.Name}}")}[kind]
    asked = [word for one in filters for word in ("--filter", one)]
    return docker(*words, *asked, step=f"list {kind}s").split()


def labelled(kind: str, label: str) -> Sequence[str]:
    return named(kind, f"label={label}")
