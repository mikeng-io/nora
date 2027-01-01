"""The client sign-ins this device keeps, one file for each server, where only this user can read
it: kept, renewed under a lock, and ended at the issuer. Each class of client keeps its own in a
folder of its own, and a file that says it is of another class is never used."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from .exits import EXIT_NOT_SIGNED_IN, EXIT_OK, EXIT_UNAVAILABLE, EXIT_WRONG_USE
from .issuer import is_removable, may_be_asked, origin_of, unregister
from .transport import DEFAULT_TIMEOUT_SECONDS, exchange, may_be_called

_REFRESH_MARGIN_SECONDS = 30
_COMMAND_LINE = "command_line"


def token_fields(tokens: dict[str, Any]) -> dict[str, Any]:
    """What is kept of an issuer's token answer."""
    return {"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token"),
            "expires_at": time.time() + float(tokens.get("expires_in") or 0)}


def name_of(origin: str, instance: Any) -> str:
    """What a sign-in is kept as: the name given at login, else its server's own host."""
    return instance if isinstance(instance, str) and instance else (
        urllib.parse.urlsplit(origin).netloc)


@dataclass(frozen=True)
class SignIns:
    """The sign-ins of one class of client. `command` is what a person runs before `login` and
    `logout`; `folder_env` names the variable that moves the folder."""

    client_class: str
    folder_name: str
    folder_env: str
    command: str

    def folder(self) -> Path:
        """Where these sign-ins are kept: as the variable says, else the user's configuration."""
        if os.environ.get(self.folder_env):
            return Path(os.environ[self.folder_env])
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(base) / "nora" / self.folder_name

    def file_for(self, origin: str) -> Path:
        """The file of the sign-in at `origin`."""
        return self.folder() / (hashlib.sha256(origin.encode()).hexdigest()[:32] + ".json")

    def save(self, origin: str, record: dict[str, Any]) -> None:
        """Keep `record` for `origin` in one step, readable by this user alone."""
        fd, temporary = tempfile.mkstemp(dir=self._made_folder(), suffix=".tmp")  # 0600, O_EXCL
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({**record, "client_class": self.client_class}, handle)
        os.replace(temporary, self.file_for(origin))

    def by_name(self) -> dict[str, str]:
        """The server of each sign-in kept here, by the name it is kept under."""
        found: dict[str, str] = {}
        try:
            paths = sorted(self.folder().glob("*.json"))
        except OSError:  # a folder this user cannot read holds no sign-in of theirs
            return found
        for path in paths:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            server = record.get("server") if isinstance(record, dict) else None
            # Only that very server's file speaks for it; whether it may be used is asked later.
            if (isinstance(server, str) and origin_of(server) == server
                    and self.file_for(server) == path and self._is_own(record)):
                found.setdefault(name_of(server, record.get("instance")), server)
        return found

    def taken(self, origin: str, name: str) -> str | None:
        """Why no new sign-in at `origin` can be kept as `name`, or None where it can."""
        if self.file_for(origin).exists():
            return f"already signed in to {origin}; run '{self.command} logout {origin}' first"
        if name in (kept := self.by_name()):
            return f"{name!r} is the sign-in at {kept[name]}; give another --instance"
        return None

    def load(self, origin: str) -> tuple[dict[str, Any] | None, str | None]:
        """The kept sign-in, or why it cannot be used. `(None, None)` when there is none."""
        path = self.file_for(origin)
        again = f"run '{self.command} logout {origin}'"
        try:
            info = path.stat()
        except FileNotFoundError:
            return None, None
        except OSError:
            return None, f"refusing {path}: unreadable"
        if info.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or info.st_uid != os.getuid():
            return None, f"refusing {path}: anyone but you can read it; {again}"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, f"refusing {path}: unreadable; {again}"
        if not isinstance(record, dict):
            return None, f"refusing {path}: malformed"
        if not self._is_own(record):
            return None, f"refusing {path}: no sign-in of '{self.command} login'"
        return record, None

    def token(
        self, server: str, *, refused: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> tuple[str | None, str | None, int]:
        """The access token kept for `server`, renewed when it has run out or is the one `refused`.
        Returns `(token, None, 0)`, `(None, None, 0)` without a sign-in, or `(None, why, exit)`."""
        origin = origin_of(server)
        if origin is None or not self._holds(origin):
            return None, None, EXIT_OK  # no sign-in: nothing is locked or created
        with self._locked(origin):
            record, why = self.load(origin)  # under the lock: another process may have renewed it
            if why is not None:
                return None, why, EXIT_NOT_SIGNED_IN
            if record is None:
                return None, None, EXIT_OK
            if not may_be_called(origin):
                return None, (f"refusing the sign-in at {origin}: without TLS it is sent to this "
                              f"device alone; run '{self.command} logout {origin}'"
                              ), EXIT_NOT_SIGNED_IN
            token, status = self._live_token(origin, record, refused, timeout_seconds)
        if token is not None:
            return token, None, EXIT_OK
        if status in (400, 401):
            return None, (f"the sign-in at {origin} has ended or may not be renewed; run "
                          f"'{self.command} logout {origin}', then '{self.command} login "
                          f"{origin}'"), EXIT_NOT_SIGNED_IN
        return None, f"cannot renew the sign-in at {origin} (status {status})", EXIT_UNAVAILABLE

    def end(
        self, server: str, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        stderr: TextIO | None = None,
    ) -> int:
        """End the sign-in at `server` by removing its registration at the issuer, then forget it.
        When the issuer could not be asked, it is kept so that this can run again."""
        err = sys.stderr if stderr is None else stderr
        origin = origin_of(server)
        if origin is None:
            err.write("wrong use: invalid server address; pass https://host\n")
            return EXIT_WRONG_USE
        path = self.file_for(origin)
        if not path.exists():
            err.write(f"not signed in to {origin}\n")
            return EXIT_OK
        with self._locked(origin):
            if self._is_anothers(path):
                err.write(f"wrong use: {path} is no sign-in of '{self.command} login'\n")
                return EXIT_WRONG_USE
            record = _record_to_end(path, origin)
            status = unregister(record, timeout_seconds) if record is not None else 401
            if status in (204, 404, 401):
                path.unlink(missing_ok=True)
        if status in (204, 404):
            err.write(f"signed out of {origin}\n")
            return EXIT_OK
        # A refused or unusable registration can never end it from here: kept, it would only stop
        # the next login.
        err.write(f"unavailable: could not end the sign-in at {origin}; " + (
            "it is forgotten here and may still be live, so end it from your devices in Nora\n"
            if status == 401 else
            f"it is kept, so run '{self.command} logout {origin}' again\n"))
        return EXIT_UNAVAILABLE

    def _made_folder(self) -> Path:
        folder = self.folder()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        return folder

    def _is_own(self, record: dict[str, Any]) -> bool:
        """Whether the record is of this class; one that names none is of the command line."""
        return bool(record.get("client_class", _COMMAND_LINE) == self.client_class)

    def _is_anothers(self, path: Path) -> bool:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(record, dict) and not self._is_own(record)

    def _holds(self, origin: str) -> bool:
        try:
            return self.file_for(origin).is_file()
        except OSError:  # a folder this user cannot read holds no sign-in of theirs
            return False

    @contextlib.contextmanager
    def _locked(self, origin: str) -> Iterator[None]:
        """Hold this server's sign-in alone: a rotated refresh token used twice ends it."""
        lock = self._made_folder() / (self.file_for(origin).stem + ".lock")
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _live_token(
        self, origin: str, record: dict[str, Any], refused: str | None, timeout: float,
    ) -> tuple[str | None, int]:
        """A live access token, renewed and saved when needed, under the caller's lock."""
        kept, expires_at = record.get("access_token"), record.get("expires_at")
        if (isinstance(kept, str) and kept and kept != refused
                and isinstance(expires_at, int | float)
                and expires_at - _REFRESH_MARGIN_SECONDS > time.time()):
            return kept, 200
        endpoint = str(record.get("token_endpoint"))
        if not may_be_asked(origin)(endpoint):
            return None, 401  # it can never be renewed from here, as when the issuer refuses it
        reply = exchange("POST", endpoint, timeout_seconds=timeout, form={
            "grant_type": "refresh_token", "refresh_token": str(record.get("refresh_token") or ""),
            "client_id": str(record.get("client_id") or "")})
        said = reply.body
        if (reply.status == 200 and isinstance(said, dict)
                and isinstance(said.get("access_token"), str)):
            # An issuer that does not rotate the refresh token leaves it out: the kept one stands.
            self.save(origin, {**record, **token_fields(
                {"refresh_token": record.get("refresh_token"), **said})})
            return said["access_token"], 200
        return None, reply.status or 0


def _record_to_end(path: Path, origin: str) -> dict[str, Any] | None:
    """The kept sign-in if its registration may be ended and no other user could have written it."""
    try:
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return None  # another user could have written where the token goes: call nothing
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and is_removable(origin, record) else None
