"""An instance's folder and the files in it, each replaced whole and private from the start."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from .names import HostError

SETTINGS_FILES = ("config.toml", "identity.toml", "policy.toml")
#: The project of the first instance, as compose.yaml names it.
_FIRST_PROJECT = "nora-public"
_INSTANCE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
_ASSIGNED = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)")
#: A value that Compose reads as it is written, without quotes.
_PLAIN = re.compile(r"[A-Za-z0-9_./:,=+@-]*")


def write(path: Path, text: str, *, mode: int) -> None:
    """Replace a file at once. Its rights are set before anything is in it."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_settings(path: Path, text: str) -> None:
    """A settings file: the containers read it as another user, and the folder is private."""
    write(path, text, mode=0o644)


def compose_template() -> str:
    """The Compose file that comes with this command, a copy of deploy/public/compose.yaml."""
    return files(__package__).joinpath("templates", "compose.yaml").read_text(encoding="utf-8")


class EnvFile:
    """`.env`, changed line by line so that comments and what somebody added stay."""

    def __init__(self, text: str = "") -> None:
        self._lines = text.splitlines()

    @classmethod
    def read(cls, path: Path) -> EnvFile:
        try:
            return cls(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise HostError(f"{path} cannot be read ({type(exc).__name__})") from None

    @property
    def text(self) -> str:
        return "\n".join(self._lines) + "\n"

    @property
    def values(self) -> Mapping[str, str]:
        return {found[1]: _value(found[2])
                for line in self._lines if (found := _ASSIGNED.fullmatch(line))}

    def get(self, name: str) -> str:
        return self.values.get(name, "")

    def heading(self, text: str) -> None:
        if f"# {text}" not in self._lines:
            self._lines += ["", f"# {text}"]

    def fill(self, name: str, value: str) -> None:
        """Set what is missing or empty."""
        if not self.get(name):
            self.set(name, value)

    def set(self, name: str, value: str) -> None:
        if not _PLAIN.fullmatch(value):
            raise HostError(f"the value for {name} holds a sign that .env cannot carry")
        line = f"{name}={value}"
        for at in reversed(range(len(self._lines))):
            found = _ASSIGNED.fullmatch(self._lines[at])
            if found and found[1] == name:
                self._lines[at] = line
                return
        self._lines.append(line)

    def write(self, path: Path) -> None:
        write(path, self.text, mode=0o600)


def _value(written: str) -> str:
    text = written.strip()
    if text[:1] in ("'", '"') and (end := text.find(text[0], 1)) > 0:
        return text[1:end]
    return re.split(r"(?:^|\s)#", text, maxsplit=1)[0].strip()


@dataclass(frozen=True)
class Instance:
    """One Nora on this computer: a folder with her settings, and what to add to a command to
    mean her."""

    folder: Path
    named: str = ""

    @classmethod
    def of(cls, folder: str | None, name: str | None) -> Instance:
        if folder is not None:
            path = Path(folder).expanduser().resolve()
            return cls(path, f" --dir {shlex.quote(str(path))}")
        name = name or "default"
        if not _INSTANCE.fullmatch(name):
            raise HostError("an instance's name is lower-case letters, digits and hyphens, "
                            "at most 31 of them")
        return cls(instances_home() / name, "" if name == "default" else f" --instance {name}")

    @property
    def env_file(self) -> Path:
        return self.folder / ".env"

    @property
    def config(self) -> Path:
        return self.folder / "config.toml"

    @property
    def compose(self) -> Path:
        return self.folder / "compose.yaml"

    @property
    def override(self) -> Path:
        return self.folder / "compose.override.yaml"

    @property
    def is_set_up(self) -> bool:
        return any(path.exists() for path in (
            self.env_file, self.config, self.compose, self.override))

    @property
    def open_to_others(self) -> bool:
        """Whether another user of this computer can get at the settings, which are readable."""
        return self.folder.is_dir() and bool(self.folder.stat().st_mode & 0o077)

    def opened(self) -> Instance:
        """Itself, where it was set up; else a refusal that says how."""
        if missing := [path.name for path in (self.env_file, self.config, self.compose)
                       if not path.is_file()]:
            raise HostError(f"no Nora is set up in {self.folder} ({', '.join(missing)} missing). "
                            f"Run: nora init{self.named}")
        return self

    def env(self) -> EnvFile:
        return EnvFile.read(self.env_file)

    def new_project(self) -> str:
        """What Docker calls it. Two folders never share one, since they would share a database."""
        if self.folder == instances_home() / "default":
            return _FIRST_PROJECT
        if self.folder.parent == instances_home():
            return f"nora-instance-{self.folder.name}"
        digest = hashlib.sha256(str(self.folder).encode()).hexdigest()[:8]
        slug = re.sub(r"[^a-z0-9]+", "-", self.folder.name.lower()).strip("-")[:30]
        return "-".join(filter(None, ("nora", slug, digest)))


def instances_home() -> Path:
    return Path.home() / ".nora" / "instances"


def backups_home() -> Path:
    return Path.home() / ".nora" / "backups"
