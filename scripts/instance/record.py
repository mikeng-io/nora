"""What is known of an installation and of each agent added to it. An added agent's folder is its
only register: `<runtime root>/instances/<name>/`, with `instance.json` in it."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

#: On every container, network and volume made for an added agent, with its project: two
#: installations on one Docker may each have an agent of the same name.
LABEL = "io.nora.instance"
FOLDER = "instances"
#: Where a door reads who else is here (nora/app/instances_api.py, scripts/komodo_deploy.py). The
#: folder is mounted, for a file that is replaced would stay the old one inside.
TOLD = "/app/instances"
#: The bridges an added agent may have; its other parts are the same for every one.
PLATFORMS = ("signal", "discord", "whatsapp", "instagram")
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
#: Parts of the first agent's own names, where another agent's would be read as one of them.
_TAKEN = frozenset({
    "nora", "default", "first", "main", "door", "public", "portal", "owner", "access", "process",
    "credential", "call", "social", "db", "redis", "media", "kratos", "keto", "hydra", "presence",
    "analytics", "bridge", *PLATFORMS, "telegram", "test", "restoring", "before",
})


class RefusedError(RuntimeError):
    """What was asked cannot be done, in words for whoever asked. Nothing was changed for it."""


def check_name(name: str) -> str:
    if not _NAME.fullmatch(name) or len(name) > 20:
        raise RefusedError("a name is at most 20 small letters, digits and single hyphens, "
                           "and begins with a letter")
    if _TAKEN & set(name.split("-")):  # also at its end: `nora_tim_main` is a login of tim
        raise RefusedError(f"{name} would read as a part of the first agent; choose another name")
    return name


@dataclass(frozen=True)
class Installation:
    """One host's agents: the first one's folder and Compose project, and the release they run.
    `manifest` is a release's; without it the images are those built on this host."""

    root: Path
    project: str
    compose: Path
    control: Path
    manifest: dict[str, Any] | None = None

    def folder(self, name: str) -> Path:
        return self.root / FOLDER / name

    @property
    def neighbours(self) -> Path:
        """The folder of the one file that every agent's public door reads (`neighbours`)."""
        return self.root / FOLDER / ".neighbours"

    def agents(self) -> list[Agent]:
        """Every added agent, by name. One whose record cannot be read stops the command."""
        found = sorted((self.root / FOLDER).glob("*/instance.json"))
        return [Agent.read(self, path.parent.name) for path in found]

    def agent(self, name: str) -> Agent:
        if not (self.folder(name) / "instance.json").exists():
            raise RefusedError(f"there is no agent {name} here; `nora instance list` names them")
        return Agent.read(self, name)


@dataclass
class Agent:
    """One added agent, by its record. `made` names what is on a server and not in its folder,
    each before it is made: only these are ever deleted."""

    home: Installation
    name: str
    address: str
    port: int
    metrics_port: int
    subnet: str
    platforms: list[str] = field(default_factory=list)
    step: str = "begun"
    wanted: str = "up"
    made: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, home: Installation, name: str) -> Agent:
        try:
            kept = json.loads((home.folder(name) / "instance.json").read_text())
            return cls(home=home, **kept)
        except (OSError, ValueError, TypeError) as exc:
            raise RefusedError(
                f"the record of {name} cannot be read ({type(exc).__name__})") from None

    def save(self) -> None:
        kept = {one.name: getattr(self, one.name) for one in fields(self) if one.name != "home"}
        write_private(self.folder / "instance.json", json.dumps(kept, indent=2) + "\n")

    def reached(self, step: str) -> None:
        self.step = step
        self.save()

    def will_make(self, *things: str) -> None:
        """Note what is about to be made, so that a stop between the two leaves it deletable."""
        if new := [thing for thing in things if thing not in self.made]:
            self.made += new
            self.save()

    @property
    def folder(self) -> Path:
        return self.home.folder(self.name)

    @property
    def project(self) -> str:
        return f"{self.home.project}-{self.name}"

    @property
    def database(self) -> str:
        return "nora_" + self.name.replace("-", "_")

    @property
    def queue(self) -> str:
        """The first part of its keys and of its users in Redis."""
        return f"nq-{self.name}"

    @property
    def bucket(self) -> str:
        return f"nora-{self.name}-media"

    @property
    def secure(self) -> bool:
        return self.address.startswith("https://")


def write_private(path: Path, text: str, *, mode: int = 0o600,
                  check: Callable[[Path], None] | None = None) -> None:
    """Replace a file whole or not at all, by one that `check` has read. Root may write here for an
    operator, so it makes a file of a name that nobody could know, and follows no link."""
    if not path.parent.exists():
        path.parent.mkdir(mode=0o700, parents=True)
        if os.geteuid() == 0:
            above = path.parent.parent.stat()
            os.chown(path.parent, above.st_uid, above.st_gid, follow_symlinks=False)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    made = Path(name)
    try:
        with os.fdopen(descriptor, "w") as file:
            file.write(text)
            file.flush()
            if os.geteuid() == 0:  # the operator still reads and replaces what root wrote
                folder = path.parent.stat()
                os.fchown(file.fileno(), folder.st_uid, folder.st_gid)
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        if check:
            check(made)
        made.replace(path)
    except BaseException:
        made.unlink(missing_ok=True)
        raise
