"""What version of herself Nora is running, and what was in each one."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("nora.infra.version")

# The baked artifact, beside the package it describes. `parents[1]` is `nora/`
# — this module is `nora/infra/version.py`. Resolved from `__file__` rather than
# from a config key because the whole grounding claim is "the file that shipped
# with this code": a configurable path is a path that can point at another
# build's manifest.
DEFAULT_MANIFEST_PATH = Path(__file__).resolve().parents[1] / "version.json"

OK = "ok"
NOTHING_FOUND = "nothing_found"
UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class VersionEntry:
    """One released version, as the build recorded it."""

    version: str
    released: str = ""
    commit: str = ""
    notes: str = ""
    changes: tuple[str, ...] = ()


@dataclass(frozen=True)
class VersionLookup:
    """R-27's three states, with the reason an operator needs when it is not `ok`."""

    status: str
    entry: VersionEntry | None = None
    known: tuple[str, ...] = ()
    reason: str = ""


def _entry_from(raw: object) -> VersionEntry | None:
    """One manifest record, or `None` when it is not one."""
    if not isinstance(raw, dict):
        return None
    version = raw.get("version")
    if not isinstance(version, str) or not version:
        return None
    changes = raw.get("changes")
    subjects = tuple(str(c) for c in changes) if isinstance(changes, list) else ()
    return VersionEntry(
        version=version,
        released=str(raw.get("released") or ""),
        commit=str(raw.get("commit") or ""),
        notes=str(raw.get("notes") or ""),
        changes=subjects,
    )


class VersionManifest:
    """The baked manifest, read at most once per process."""

    def __init__(self, path: Path | None = None) -> None:
        # Resolved HERE rather than as a parameter default, so the baked
        # location stays one name a test can repoint (a default is bound once,
        # at def time, and monkeypatching the constant afterwards would silently
        # do nothing — the shape that makes a wiring test decorative).
        self._path = Path(path) if path is not None else DEFAULT_MANIFEST_PATH
        self._read = False
        self._version = ""
        self._entries: dict[str, VersionEntry] = {}
        self._reason = ""

    def _load(self) -> None:
        """Read the file once, recording WHY it could not be read when it could not."""
        if self._read:
            return
        self._read = True
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._reason = "absent"
            log.info(
                "version manifest %s is absent — this build was not stamped "
                "(ordinary in a source checkout); version answers stay unavailable",
                self._path,
            )
            return
        except (OSError, ValueError) as exc:
            self._reason = "unreadable"
            log.warning("version manifest %s is unreadable: %s", self._path, exc)
            return
        if not isinstance(raw, dict):
            self._reason = "unreadable"
            log.warning("version manifest %s is not an object", self._path)
            return
        current = raw.get("version")
        if not isinstance(current, str) or not current:
            # A manifest that cannot say what is RUNNING is unreadable, not
            # empty: the one question this file exists to answer is unanswered,
            # so quoting the rest of it would be describing an artifact nothing
            # tied to this process.
            self._reason = "no_current_version"
            log.warning("version manifest %s names no running version", self._path)
            return
        self._version = current
        listed = raw.get("versions")
        for item in listed if isinstance(listed, list) else ():
            entry = _entry_from(item)
            if entry is not None:
                self._entries[entry.version] = entry

    @property
    def path(self) -> Path:
        return self._path

    def known(self) -> tuple[str, ...]:
        """Every version the manifest holds an entry for, oldest declaration first."""
        self._load()
        return tuple(self._entries)

    def current(self) -> VersionLookup:
        """What this process is running."""
        self._load()
        if not self._version:
            return VersionLookup(status=UNAVAILABLE, reason=self._reason or "absent")
        entry = self._entries.get(self._version) or VersionEntry(version=self._version)
        return VersionLookup(status=OK, entry=entry, known=self.known())

    def lookup(self, which: str) -> VersionLookup:
        """What was in a NAMED version."""
        self._load()
        if not self._version:
            return VersionLookup(status=UNAVAILABLE, reason=self._reason or "absent")
        wanted = _normalise(which)
        for name, entry in self._entries.items():
            if _normalise(name) == wanted:
                return VersionLookup(status=OK, entry=entry, known=self.known())
        return VersionLookup(status=NOTHING_FOUND, known=self.known())


def _normalise(raw: str) -> str:
    """`v2`, `V2`, ` 2 ` → `v2`; `6.1.0`, `V6.1.0` → `v6.1.0`."""
    text = str(raw).strip().lower()
    if text[:1].isdigit():
        return f"v{text}"
    return text
